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

## Profil sous charge : où passent les 38 à 41 ms par lot

*Mesuré avant toute modification. Charge : 2 × 7 500 év/s visés, générateur sur `taskset -c 3`, version C.*

**La limite de CPU s'applique bien.**

| Niveau | Valeur constatée |
| --- | --- |
| Compose | `cpus: 1.5` |
| Docker | `NanoCpus=1500000000` |
| cgroup | `cpu.max = 150000 100000` |

Pendant la mesure profilée, le noyau a bridé l'API 16 fois, pour 0,63 s au total. Le CPU échantillonné ne dépasse jamais 153 %.

**Deux instruments, deux rôles.**

- `cProfile` a été activé dans l'API par un correctif temporaire, non commité. Il mesure le temps écoulé, dont 16 s d'attente dans `epoll`, et pénalise le code fait de nombreux petits appels. Il sert à **localiser**.
- Un chronomètre `perf_counter` par étape, sans profileur, donne les **durées réelles**.
- Le CPU total vient du cgroup : **41 ms par lot**.

| Étape | ms/lot (chronomètre) | Constat |
| --- | ---: | --- |
| 1a `json.loads` | 4,65 | C, incompressible |
| 1b structure | 5,24 | Python : plus d'un million d'appels à `_is_str` pour 300 lots |
| 2 PoW, 4 clé, 6 horloge | 0,12 | négligeable |
| 3 canonisation + SHA-256 du payload | **11,93** | 500 appels à `json.dumps`, et un encodeur reconstruit à chaque appel |
| 5 signature | 1,16 | dont 0,83 ms de vérification ECDSA |
| Feuilles Merkle (500 SHA-256) + racine | 3,13 | |
| **Somme des contrôles** | **≈ 26,2** | |
| Hors contrôles | ≈ 15 | HTTP et lecture du corps ≈ 2 ms ; scrape `/metrics` ≈ 0,8 ms/lot (38 ms par scrape) ; psycopg ≈ 1 ms ; le reste dans la boucle asyncio |

**L'hypothèse `h11` est fausse** : l'analyse HTTP coûte environ 1 ms par lot.

Le ramasse-miettes est négligeable : 13,19 ms avec, 13,65 ms sans, sur le chemin 1 + 3.

**Le GIL, mesuré hors ligne** (accélération de 4 threads par rapport à 1) :

| Opération | Accélération | GIL |
| --- | ---: | --- |
| Vérification ECDSA (`cryptography` 45) | × 0,93 | tenu |
| SHA-256 du payload (220 Ko) | × 1,35 | relâché en partie |
| 500 SHA-256 de feuilles | × 0,84 | tenu |
| Canonisation | × 0,84 | tenue |

**Ordre de grandeur.** À 15 000 év/s, soit 30 lots/s, 41 ms par lot font 1,23 cœur. Un seul processus Python plafonne à 1 cœur : **l'objectif est hors de portée d'un seul processus**, quelles que soient les petites optimisations. V2 ajoutera environ 10 ms par lot : masquage, pseudonymes, chiffrement et insertion des `events`.

## Gains proposés, du moins coûteux au plus coûteux

Aucune dépendance nouvelle dans ces propositions.

| # | Changement | Coût | Gain attendu | Risque |
| --- | --- | --- | --- | --- |
| 1 | Canonisation par l'encodeur C de la bibliothèque standard, construit une seule fois (`json.encoder.c_make_encoder`) | ~20 lignes et un test | Hors ligne : 6,5 → 4,0 ms. Sous charge : environ −4 ms | Fonction interne de `json` : retour à `hklib.canonical_json` si elle est absente. Octets identiques à `hklib` à tester (déjà vérifié sur le corpus et des cas piégés) |
| 2 | Contrôle de structure sans fonctions auxiliaires, tests de type en ligne | ~1 h, les 42 tests de structure servent de filet | 5,2 → environ 3 ms | Faible, couvert par les tests |
| 3 | Racine Merkle calculée sur place, en réutilisant les feuilles | ~15 lignes | Environ −0,5 ms | Faible ; à comparer avec `hklib.merkle_root` |
| 4 | Pool de threads pour la signature et les SHA-256 | ~30 lignes | **≤ 0,5 ms**, seulement sur le SHA-256 du payload | **Déconseillé.** La vérification ECDSA garde le GIL (× 0,93), les petits SHA-256 aussi : rien n'est gagné, et on ajoute des changements de contexte |
| 5 | Un processus de calcul à côté de la boucle (`ProcessPoolExecutor`, bibliothèque standard) qui reçoit les octets bruts, fait les contrôles 1, 3, 5, la racine Merkle (puis le nettoyage de V2) et renvoie un petit résultat. La boucle garde la fenêtre PoW, la base et HTTP | ~½ journée | Retire environ 25 ms par lot de la boucle et utilise le 0,5 vCPU restant du quota. Le coût de transfert (220 Ko aller) est à mesurer | Ordre des contrôles à préserver : la difficulté exigée est fixée à la réception, puis transmise au processus |
| 6 | 2 workers Uvicorn | ~1 journée | Utilise tout le quota de 1,5 vCPU | Le socle n'y est pas prêt : registre Prometheus multiprocessus, fenêtre PoW partagée, tâches de fond à confier à un seul processus (`docs/V0-decisions.md`, partie 2) |

**Recommandation : 1, puis 2 et 3, mesurer, puis 5.**

- 1 à 3 font descendre le coût à environ 34 ms par lot : c'est utile, mais insuffisant seul.
- Sans 5 ou 6, un seul processus reste saturé à 30 lots/s, d'autant que V2 ajoute environ 10 ms par lot.
- 5 coûte moins cher que 6 : il ne touche ni aux métriques ni aux tâches de fond.
- 4 n'apporte rien.

## Gains 1, 2 et 3 appliqués, et coût hors contrôles (14/12/2026)

### Ce qui a changé

- **Contrôles (`api/app/ingest.py`)**
  - Canonisation : un encodeur C construit une seule fois, avec repli sur `hklib`.
  - Structure : tests de type en ligne.
  - Racine Merkle calculée sur place.
- **Fonction pure `process_batch(raw, window_events_before, trusted_fingerprint, now=None) -> Outcome`**
  - Elle fait les contrôles 1 à 6 et la racine Merkle.
  - Sans état global, sans métrique, sans base ; son résultat passe par `pickle` (testé).
  - Elle reçoit le nombre d'événements déjà dans la fenêtre et calcule la difficulté exigée, lot courant compris. Elle ne reçoit pas la difficulté elle-même : la taille du lot n'est connue qu'après le décodage.
  - `Ingestor.handle` garde l'état : fenêtre, métriques, refus, contrôle 7 en base.
  - Le point 5 (pool de processus) n'est pas fait.
  - Pour le point 5 : aujourd'hui, `handle` lit la fenêtre, appelle `process_batch` puis ajoute le lot, sans `await` entre les deux. Le compte est donc exact. Avec un pool de processus, les lots en cours de calcul ne se verraient pas entre eux. Il faudra ajouter le lot à la fenêtre avant l'envoi, à partir d'un compte d'événements fait dans la boucle.
- **Octets identiques à `hklib` : tests gardés et étendus**
  - Tout le corpus, événement par événement et en tableau.
  - Cas piégés : ` `, `-0.0`, `1e300`, émoji, entiers 64 bits, chaîne vide, 4096 caractères.
  - 2000 valeurs aléatoires.
  - NaN refusé.
  - Racine Merkle comparée à `hklib.merkle_root` pour 1 à 69, 127 à 129, 255 à 257 et 500 feuilles.
  - Au total, 157 tests passent.
- **Coûts hors contrôles (`api/app/main.py`, `docker-compose.yml`, `api/Dockerfile`)**
  - Healthcheck Docker sans `urllib`.
  - Bibliothèque standard précompilée.
  - Middleware ASGI pur.
  - `/health` lit l'état MinIO mesuré en tâche de fond, s'il a moins de 5 s.
  - Séries `*_created` retirées.

  Le détail est donné plus bas.

### Les ~15 ms hors contrôles : d'où ils venaient

Mesures sur la version d'avant :

| Source | Mesure | Coût |
| --- | --- | --- |
| **Healthcheck Docker** : `python -c "import urllib.request…"` toutes les 5 s, dans le cgroup de l'API | `getrusage` dans le processus : 340 ms de CPU par exécution, dont 290 ms pour importer `urllib`. La bibliothèque standard de l'image n'est pas précompilée (`__pycache__` vide) | **68 ms/s**, en permanence |
| `/health` (sonde blackbox toutes les 2 s) : 3 appels MinIO en threads à chaque appel | 7,0 ms de CPU par appel (cgroup, 100 appels) | 3,5 ms/s |
| `/metrics` (Prometheus toutes les 2 s) | 4,6 ms par appel, 187 séries | 2,3 ms/s |
| CPU de l'API au repos, total | cgroup sur 20 s | **106 ms/s** |
| Middleware `@app.middleware("http")` (BaseHTTPMiddleware + flux anyio) | profil sous charge | ~2 ms par lot |
| Boucle asyncio, h11, uvicorn | profil | ~3,3 ms par lot |
| psycopg (mogrify et envoi de la transaction) | profil | ~1 ms par lot |
| prometheus_client (compteurs à chaque lot) | profil | ~0,7 ms par lot |

À 30 lots/s, le fond de 106 ms/s représente à lui seul environ 3,5 ms par lot. Ce fond est surtout le healthcheck. Il ne figurait pas dans le profil, parce qu'il tourne dans un autre processus du même cgroup.

### Gains faciles appliqués

| Changement | Avant | Après |
| --- | --- | --- |
| Healthcheck : socket brut et `GET /health`, au lieu d'`urllib`. Même condition, réponse 200 | 340 ms par exécution | 146 ms |
| Bibliothèque standard précompilée dans l'image (`compileall`, hors ligne) | 146 ms | **65 ms** |
| `/health` lit l'état MinIO mesuré par `storage_watch`, désormais toutes les 2 s. Au-delà de 5 s, mesure directe | 7,0 ms par appel | 2,9 ms |
| `disable_created_metrics()` : aucun tableau de bord ne lit `*_created` | 4,6 ms par appel de `/metrics` | 3,0 ms |
| Middleware ASGI pur, à la place de `@app.middleware("http")`. Mêmes métriques, `route`, `method` et `code` inchangés | ~2 ms par lot (profil) | voir ci-dessous |
| **CPU de l'API au repos** | **106 ms/s** | **40 ms/s** |

### Contrôles seuls, hors ligne

Lot de 500 événements, médiane de 300, mesures alternées, un seul cœur (`taskset -c 2`) :

| Étape | Avant | Après | Gain |
| --- | --- | --- | --- |
| `json.loads` (même code : témoin du bruit de mesure) | 1,91 ms | 1,91 ms | 0 % |
| 1 structure | 1,81 | 1,40 | −23 % |
| 3 canonisation + SHA-256 du payload | 4,69 | 3,29 | −30 % |
| 5 signature (clé rechargée à chaque lot, ~0,04 ms) | 0,50 | 0,54 | +9 % |
| Racine Merkle (feuilles données) | 0,48 | 0,46 | −3 % |
| **Lot complet, contrôles 1 à 6 + Merkle** | **10,74** | **8,92** | **−17 %** |

Le gain 3 (Merkle) est nul en pratique. Il est gardé parce qu'il réutilise les feuilles et qu'il est testé contre `hklib`.

### Sous charge, mêmes conditions, avant et après

Conditions :

- les deux versions sont mesurées le même jour, avec le même script ;
- `--instances 2 --duration 10 --cpus 3 --difficulty 8` ;
- de nouvelles graines à chaque passage ;
- la version « avant » est le commit `2be5af9`, reconstruit pour l'occasion.

La ligne « CPU par lot » est le delta `usage_usec` du cgroup sur tout le passage, divisé par le nombre de lots. C'est un chiffre brut : il compte le repos, les sondes et `/metrics`.

| Version | Débit visé | Atteint | Codes | Serveur p50 / p99 | Client p99 | CPU moyen (1 cœur = 100 %) | **CPU par lot** |
| --- | --- | --- | --- | --- | --- | --- | --- |
| avant | 2 × 12 000 | 24 014 év/s | 480 × 202 | 22 / 248 ms | 671 à 688 ms | 87 %, max 145 % | **24,0 ms** |
| avant | 2 × 12 000 | 24 005 | 480 × 202 | 35 / 260 | 756 à 760 | 85 %, max 137 % | **24,4** |
| avant | 2 × 7 500 | 15 045 | 300 × 202 | 19 / 100 | 138 à 150 | 65 % | **28,4** |
| après | 2 × 12 000 | 24 050 | 480 × 202 | 21 / 49 | 74 à 141 | 60 %, max 88 % | **15,9** |
| après | 2 × 12 000 | 24 054 | 480 × 202 | 17 / 76 | 168 à 179 | 64 %, max 94 % | **16,2** |
| après | 2 × 7 500 | 15 072 | 300 × 202 | 17 / 50 | 57 à 80 | 48 % | **18,8** |

À 7 500, le CPU par lot est plus élevé, parce que le fond fixe se répartit sur moins de lots.

Un passage « après » exploratoire, lancé juste après la reconstruction de l'image, a donné un serveur p99 de 460 ms. Il n'est pas compté dans le tableau.

Lecture :

- **Coût par lot : 24 → 16 ms, soit −34 %, à débit égal.**
  - Environ 1,8 ms vient des contrôles (mesure hors ligne).
  - Environ 3,7 ms vient du fond retiré : (106 − 40) ms/s × ~27 s / 480 lots.
  - Le reste, environ 2,5 ms, est déduit par différence : c'est surtout le middleware.
- **Budget de 1,5 vCPU**
  - Le budget est de 1 500 ms de CPU par seconde. À 16 ms par lot, cela donnerait en théorie ~94 lots/s.
  - Avec un seul processus, le plafond est un cœur : ~62 lots/s, soit ~31 000 év/s, avant le coût de V2.
  - À 2 × 12 000, l'API utilise en moyenne 0,6 cœur sur 1,5.
- **Latence** : le p99 serveur passe de 250 ms à 50–76 ms, parce que la boucle n'est plus saturée par moments. Le max de CPU dépassait 100 % avant : c'était le healthcheck, un second processus.
- **Écart avec les mesures précédentes**
  - Les « 38 à 41 ms par lot » de la partie « profil » venaient d'un autre calcul : le CPU en charge pendant un passage plus lent (14 000 év/s), avec chronométrage par étape, donc un fond réparti sur moins de lots.
  - Le passage C n'avait atteint que 19 984 év/s ; l'ancienne version, remesurée aujourd'hui, atteint 24 000 év/s. La cause de l'écart n'est pas établie : la charge de la machine n'était sans doute pas la même.
  - Seule la comparaison de ce tableau est faite à conditions identiques.
- **Intégrité après les changements**
  - `scripts/v1_controles.py --etape 7` : 22 cas et la course passent (1 × 202, 19 × 409), sans aucun objet MinIO.
  - `scripts/verifier_garde.py` : 8 lots, `merkle_root` et `current_hash` identiques à `hklib`. Chaîne de 2 864 maillons, 0 rupture.

## Pic non expliqué et suivi pour V2

Le 14/12/2026 vers 20:20 UTC, pendant la vérification de la cible `postgres`, un passage à 2 × 12 000 év/s (graines 9501 et 9502) a donné un serveur p50 ≈ 326 ms et p99 ≈ 2 378 ms. Les deux passages suivants, dans les mêmes conditions, donnent 69 et 140 ms. Le bridage CPU n'était pas relevé à ce moment-là : la cause n'est pas établie.

Depuis, chaque passage de `scripts/mesure_charge.py` ajoute une ligne à `docs/mesures/charge.jsonl`. Chaque ligne contient :

- l'étiquette (`--label`), le commit et les graines ;
- le débit atteint et les codes ;
- les p50 et p99 du serveur, et le p99 client de chaque instance ;
- le CPU par lot ;
- le bridage `cpu.stat` de l'API et de `hot` ;
- le CPU de la machine et la charge.

Le script affiche aussi les tranches de 0,5 s les plus bridées. Si le pic revient pendant V2, ces relevés diront s'il vient :

- du quota de l'API ;
- du quota de la base ;
- d'une contention de la machine.
