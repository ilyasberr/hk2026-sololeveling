# V1 : mesures de charge et verrou de la chaîne de garde

*14 décembre 2026. Base de dev, MinIO de dev, 1 worker Uvicorn. En V1, un lot accepté n'écrit encore que `custody` ; V2 ajoutera `events` et la file d'archivage.*

## Conditions, identiques pour chaque mesure

Commande : `python scripts/mesure_charge.py --rate 12000 --instances 2 --duration 10 --seeds <s1> <s2> --cpus 3`

| Paramètre | Valeur |
| --- | --- |
| Générateur | 2 × `load` à 12 000 év/s visés, 10 s, lots de 500, difficulté 8, bridés sur 1 CPU (`taskset -c 3`) |
| API | limite du compose : 1,5 vCPU, 1 processus |
| CPU de l'API | lu dans son cgroup (`cpu.stat`) toutes les 0,5 s |
| Latence serveur | différence de `hk_ingestion_seconds` avant/après ; le seau le plus haut est 2,5 s |
| Verrou | attente mesurée dans la base (`clock_timestamp() - statement_timestamp()`) ; détention = de la prise du verrou à la fin du `COMMIT` |

## Résultats

| Version | Événements/s atteints | Serveur p50 / p99 | Attente du verrou p50 | Détention du verrou p50 (p99) | CPU de l'API |
| --- | ---: | ---: | ---: | ---: | ---: |
| A · verrou pris en Python, 4 allers-retours | 11 945 | 1 977 / 2 500+ ms | 287 à 316 ms | 34 à 43 ms (73 à 823) | 89 % |
| B · fonction SQL `custody_append`, pipeline psycopg | 13 713 | 1 803 / 2 500+ ms | 181 à 221 ms | 46 à 57 ms (101 à 506) | 93 % |
| **C · fonction SQL, transaction en un seul message** | **19 984** | **327 / 939 ms** | **0,4 à 2,0 ms** | **1,2 à 1,3 ms (4,6 à 85)** | 93 % |

Toutes les réponses sont des `202` dans les trois mesures (480 lots sur 480).

## Lecture

- **A confirme la cause.** Le travail sous verrou (lire la tête, une insertion) prend une fraction de milliseconde. Pourtant, le verrou reste détenu 34 à 43 ms : entre ses allers-retours, la transaction attend son tour dans la boucle d'événements, saturée par le CPU des autres lots. La chaîne plafonne alors à environ 27 lots/s.
- **B ne suffit pas.** En mode pipeline, `await conn.execute()` rend la main à la boucle après l'envoi de l'appel. Le `COMMIT` ne part qu'au tour suivant de la coroutine, et le verrou reste donc tenu pendant un passage dans la boucle.
- **C règle le verrou.** `BEGIN`, les insertions de l'appelant, `custody_append` en dernier, puis `COMMIT` partent dans un seul message (connexion en autocommit, liaison des paramètres par psycopg côté client). Le serveur enchaîne tout sans attendre le client. Le rejeu reste tranché par `custody_batch_id_key`.

## Ce qui reste : le CPU par lot

À 15 000 év/s visés (2 × 7 500, mêmes conditions, version C), on n'atteint que 12 520 év/s. La latence serveur est de 289 ms en p50 et 2 125 ms en p99, et l'API tourne à 95 % d'un cœur. Cela fait environ **38 ms de CPU par lot**, alors que les 7 contrôles en coûtent environ 12 ms (profil hors ligne).

Le reste vient du chemin de la requête. Hypothèse à vérifier par un profil : Uvicorn analyse les corps de 220 Ko avec `h11`, un analyseur HTTP en Python pur, car `httptools` n'est pas dans `vendor/wheels/`. Les autres pistes sont la sérialisation des réponses, le middleware et Prometheus.

L'objectif du sujet (p99 ≤ 50 ms à 15 000 év/s) n'est **pas atteint**.

## Chaîne de garde : vérifications après le changement

- `custody_append` donne le même `current_hash` que `hklib.custody_hash`, y compris sur un cas piégé : `batch_id` en majuscules, `source_module` accentué, `created_at` avec fractions de seconde et `+02:00`, nonce `bigint` maximal, difficulté 8.
- `scripts/verifier_garde.py` envoie des lots de 1, 2, 3, **37** et 500 événements, plus 3 lots aux champs inhabituels. Racines Merkle et `current_hash` sont identiques à `hklib`. La chaîne relue en base compte 1 464 maillons, sans rupture, avec des `previous_hash` tous distincts, avant comme après le changement.
- `scripts/v1_controles.py` passe ses 21 cas. Course : 20 copies simultanées du même lot donnent 1 `202`, 19 `409` et un seul maillon.
- Les migrations 001, 002 et 003 s'appliquent sans erreur sur une base neuve.

**Point d'attention.** Un `batch_id` envoyé en majuscules est rangé en minuscules par PostgreSQL (type `uuid`). Le hash porte sur la chaîne reçue : un recalcul depuis la base doit en tenir compte.
