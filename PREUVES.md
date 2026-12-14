# Preuves — équipe sololeveling

Cochez un point (`- [x]`) seulement quand vous l'avez **constaté**, et écrivez sa preuve juste en dessous : commande lancée et résultat, requête SQL, capture (fichier dans `preuves/`). Le jury refait les mêmes vérifications.

## Partie 1 — Démarrer le socle

- [ ] `docker compose up -d --pull never` démarre les 12 services, réseau coupé
- [x] `GET /health` répond `healthy` avec `hot`, `n1`, `n2`, `n3`
  - 14/12/2026, `curl -s localhost:19443/health` : `"status":"healthy"`, `hot`, `n1`, `n2`, `n3` tous `healthy`, environ 6 s après `up`. Réserve : MinIO de dev (`cgr.dev/chainguard/minio`, via `.env` local), l'image du kit n'étant plus téléchargeable. À refaire avec le dossier d'images des organisateurs.
- [x] Grafana s'ouvre sur `http://localhost:${HK_GRAFANA_PORT}` sans mot de passe
  - `curl localhost:19300/api/health` : `200`, sans authentification (accès anonyme Viewer).
- [x] Grafana s'ouvre sur la Synthèse du jury ; les 6 tableaux de bord des épreuves sont présents
  - `/api/dashboards/home` : « HK 2026 — Synthèse du jury » ; dossier « HK 2026 — Épreuves du jury » : épreuves A, B, C, D, F, G.
- [x] les tests de `api/tests` passent
  - `../.venv-api/bin/python -m pytest api/tests -q` : `5 passed`.
- [x] un lot du générateur arrive sur `/ingest/batch`
  - `hk2026_generator.py generate --count 25` puis `POST /ingest/batch` : `HTTP 501`, `non codé (partie 2 de SUJET.md)`. État attendu en V0.
- [ ] chaque membre de l'équipe sait réinitialiser la plateforme

### Journal de V0, 14/12/2026 vers 17:40 UTC

Sorties brutes, sans retouche. Réserve : les trois MinIO tournent sur l'image de dev `cgr.dev/chainguard/minio` (fixée par empreinte dans le `.env` local), car l'image du kit n'est plus téléchargeable. À refaire avec le dossier d'images des organisateurs.

**Lot valide du générateur, puis envoi sur `POST /ingest/batch`** (`501` attendu en V0) :

```text
$ python "../Phase 1 HK_2026/KIT/generator-dev/hk2026_generator.py" generate --count 25 --output lot.json
Lot écrit: lot.json (25 événements)
$ python "../Phase 1 HK_2026/KIT/generator-dev/hk2026_generator.py" verify --file lot.json
VALID: hash, signature P-256 et PoW conformes
```

```text
$ curl -sS -i -X POST http://localhost:19443/ingest/batch -H "Content-Type: application/json" --data-binary @lot.json
HTTP/1.1 501 Not Implemented
date: Mon, 14 Dec 2026 17:40:11 GMT
server: uvicorn
content-length: 45
content-type: application/json

{"detail":"non codé (partie 2 de SUJET.md)"}
```

**Tests `hklib`** (lancés avec `../.venv-api/bin/python`, mêmes versions de bibliothèques que l'image de l'API) :

```text
$ python -m pytest api/tests -v
api/tests/test_hklib.py::test_canonicalization PASSED                    [ 20%]
api/tests/test_hklib.py::test_pow PASSED                                 [ 40%]
api/tests/test_hklib.py::test_merkle PASSED                              [ 60%]
api/tests/test_hklib.py::test_custody PASSED                             [ 80%]
api/tests/test_hklib.py::test_ecdsa PASSED                               [100%]
============================== 5 passed in 0.13s ===============================
```

**`/health`** :

```text
$ curl -sS -i http://localhost:19443/health
HTTP/1.1 200 OK
date: Mon, 14 Dec 2026 17:40:16 GMT
server: uvicorn
content-length: 256
content-type: application/json

{"status":"healthy","timestamp":"2026-12-14T17:40:17.037909Z","dependencies":{"hot":{"status":"healthy","latency_ms":0.92},"n1":{"status":"healthy","latency_ms":3.07},"n2":{"status":"healthy","latency_ms":2.97},"n3":{"status":"healthy","latency_ms":3.36}}}
```

**`docker compose ps`** (12 services ; `storage-init` sort en `0` après avoir créé les buckets, c'est son rôle) :

```text
$ docker compose ps -a --format "table {{.Service}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}"
SERVICE             IMAGE                                                                                              STATUS                         PORTS
api                 hk2026-sololeveling/api:local                                                                      Up About an hour (healthy)     0.0.0.0:19443->8080/tcp, [::]:19443->8080/tcp
blackbox            hk2026/blackbox-exporter:v0.25.0                                                                   Up About an hour               9115/tcp
cadvisor            hk2026/cadvisor:v0.49.1                                                                            Up About an hour (healthy)     8080/tcp
cold-n2             cgr.dev/chainguard/minio@sha256:f6ecf956e424c4c2e1fc441a1066a49bf6fc941712572799185bc9670a595990   Up About an hour               
cold-n3             cgr.dev/chainguard/minio@sha256:f6ecf956e424c4c2e1fc441a1066a49bf6fc941712572799185bc9670a595990   Up About an hour               
grafana             hk2026/grafana:12.1.0                                                                              Up About an hour               0.0.0.0:19300->3000/tcp, [::]:19300->3000/tcp
hot                 hk2026/timescaledb:2.18.2-pg16                                                                     Up About an hour (healthy)     5432/tcp
node-exporter       hk2026/node-exporter:v1.8.2                                                                        Up About an hour               9100/tcp
postgres-exporter   hk2026/postgres-exporter:v0.15.0                                                                   Up About an hour               9187/tcp
prometheus          hk2026/prometheus:v3.5.0                                                                           Up About an hour               9090/tcp
storage-init        hk2026-sololeveling/api:local                                                                      Exited (0) About an hour ago   
warm-n1             cgr.dev/chainguard/minio@sha256:f6ecf956e424c4c2e1fc441a1066a49bf6fc941712572799185bc9670a595990   Up About an hour
```

## Partie 2 — Recevoir les lots sans se faire tromper

Toutes les preuves ci-dessous viennent de `scripts/v1_preuves.py`, lancé le 14/12/2026 de 20:04:33 à 20:05:55 UTC. Les sorties brutes sont dans le journal de V1, sous cette liste.

- [x] un lot valide du générateur est accepté (`202`)
  - `generate --count 25`, puis `POST /ingest/batch` : `HTTP 202`, avec `batch_id`, `event_count` 25, `merkle_root`, `previous_hash` et `current_hash`.
  - `merkle_root` et `current_hash` sont identiques à `hklib` sur des lots de 1, 2, 3, 37 et 500 événements (`scripts/verifier_garde.py`) ; la chaîne relue en base n'a aucune rupture.
- [x] chaque lot fautif de `sample-corpus` reçoit le code attendu
  - Sur l'API, avec l'horloge réelle : 04 → `403 signature`, 07 → `429 pow`, 08 → `422 clock`.
  - 06 (`409` attendu) reçoit d'abord `422 clock`. Ses fixtures sont datées du 15/01/2026, et le manifest pose la précondition « fixture time accepted ».
  - À la date des fixtures (fonction pure `process_batch`, contrôles 1 à 6), 05 et 06 passent les contrôles 1 à 6 avec le même `batch_id`. Le `409` vient donc du contrôle 7, en base : il est démontré sur des lots régénérés (rejeu `409`, rejeu en majuscules `409`, course 1 × `202` / 19 × `409`).
  - 01, 02, 03 et 05 sont des lots valides, refusés en direct par la seule horloge, comme prévu.
- [x] un lot qui cumule plusieurs défauts reçoit le code du premier contrôle raté
  - `v1_controles.py` : structure + PoW → `422 structure` ; PoW + hash → `429 pow` ; hash + autre clé → `422 hash` ; clé + horloge → `403 key` ; signature + horloge → `403 signature`.
- [x] un lot signé correctement mais avec une autre clé est refusé en `403`
  - `v1_controles.py`, cas « clé : lot signé par une autre clé » : `403 key`. Les tests unitaires couvrent aussi une clé mal formée et des octets qui ne sont pas une clé.
- [x] un rejeu est refusé en `409`, un lot décalé de 5 min en `422`
  - Rejeu `409 replay`, y compris avec le `batch_id` en majuscules. −5 min et +5 min : `422 clock`. Bornes testées : ±119,999 s acceptées, ±120 s refusées.
  - Course de 20 copies simultanées : 1 × `202`, 19 × `409`, Δcustody = 1.
- [x] après chaque refus : aucune ligne dans `events` ni `custody`, aucun objet MinIO, une ligne dans `rejections`
  - `v1_controles.py` : pour chacun des 21 refus, Δevents = 0, Δcustody = 0, Δrejections = 1. Objets MinIO n1/n2/n3 : 0 avant, 0 après.
  - La ligne de refus contient seulement la date, le `batch_id` (s'il a la forme d'un UUID), la cause, le code et l'expéditeur pseudonymisé (HMAC tronqué à 16 caractères), jamais le contenu.
- [x] au-delà de 20 000 événements/s, `hk_pow_difficulty` passe à 8 en moins de 2 s, puis revient à 6
  - Charge de 2 × 12 000 év/s, `/metrics` relu toutes les 0,25 s : la difficulté passe à 8 sur le relevé même où la fenêtre dépasse 20 000 (21 000), soit un écart de 0,00 s.
  - Elle revient à 6 au relevé où la fenêtre repasse sous 20 000 (19 500), 0,26 s après le dernier relevé à 8. Fenêtre maximale : 29 000.
- [x] les 6 métriques de la partie, `hk_rejections_total{cause}` et `hk_pow_window_events` bougent dans Grafana
  - Vérifié par les requêtes, via la source de données Prometheus de Grafana, et non à l'œil. Sur 15 min, chacune augmente :
    - `hk_logs_received_total`, `hk_logs_accepted_total` ;
    - `hk_batches_total{accepted,rejected}`, `hk_ingestion_seconds` ;
    - `hk_pow_validations_total{accepted,rejected}` ;
    - `hk_pow_difficulty` (max 8) et `hk_pow_window_events` (max 31 500) ;
    - `hk_rejections_total` pour les 7 causes.
- [ ] tableaux de bord A, B et D : aucune case « pas de mesure » dans la lecture simple
  - **Pas encore.** Les 18 cases ont été évaluées par leurs requêtes exactes ($__range = 15 min).
  - **A « Erreurs du serveur (5xx) »** : « pas de mesure » tant qu'aucune erreur n'était survenue. Corrigé : les séries 500 et 503 de `/ingest/batch` sont créées à 0 au démarrage. La case vaut 0 depuis.
  - **A « CPU utilisé » et B « Redémarrages de conteneurs »** : « pas de mesure ». L'image cAdvisor du kit (v0.49.1, API Docker 1.41) est refusée par Docker 29.1.3 de cette machine (« client version 1.41 is too old ») : elle ne voit aucun conteneur. Ce n'est pas lié au code de l'équipe ; question posée aux organisateurs (`docs/questions-organisateurs.md`, question 7).
  - **D « Refus déclarés = refus enregistrés ? »** : toujours « pas de mesure ».
    - Première cause, corrigée le 14/12 vers 20:17 UTC. `postgres-exporter`, bridé à 0,05 vCPU par le compose (87 % des périodes bridées), met 0,8 à 2,7 s à répondre, au-delà du délai de 2 s de Prometheus. Ajout de `scrape_timeout: 4s` au job `postgres` de `prometheus.yml` (intervalle 5 s ; autorisé par SUJET.md : « Vous pouvez tout modifier […] tant que les règles ci-dessus restent vraies »).
    - Résultat sur 5 min, charge de 2 × 12 000 év/s comprise : `min_over_time(up{job="postgres"}[5m])` = 1 ; 60 relevés sur 60 ; durée moyenne 1,54 s, max 2,34 s (ce relevé aurait échoué avec 2 s). `hk_db_rows_rejections` est maintenant lu (339).
    - Seconde cause, non corrigée : la requête du panneau, `abs(sum(hk_rejections_total) - hk_db_rows_rejections)`, ne peut pas apparier ses deux termes. `sum(...)` n'a aucune étiquette, alors que `hk_db_rows_rejections` porte `instance`, `job` et `server`. La requête telle quelle est vide ; le même calcul avec `on()` donne 339. Le panneau est dans `monitoring/grafana/jury/`, qu'on ne modifie pas (question 8 aux organisateurs).
    - Même appariée, cette case comparerait un compteur de l'API remis à 0 à chaque redémarrage avec le total des refus en base depuis la création du volume (339). Elle ne vaut 0 que si l'API n'a pas redémarré depuis la création de la base. Point à trancher avant V4.
  - **B « L'API reste debout »** valait 0 sur 15 min, à cause des reconstructions de l'API pendant la mesure ; la sonde est à 1 depuis.
  - Toutes les autres cases ont une valeur.

### Journal de V1, 14/12/2026 vers 20:05 UTC

Sorties brutes de `../.venv-tools/bin/python scripts/v1_preuves.py`, sans retouche.

**Lot valide du générateur :**

```text
$ hk2026_generator.py generate --count 25 --seed 1461735991 --output lot.json
$ curl -sS -X POST localhost:19443/ingest/batch -H 'Content-Type: application/json' --data-binary @lot.json
HTTP 202
{"status":"accepted","batch_id":"6cf4eb7a-053f-42bb-adbc-5ae78de6fc5c","event_count":25,"merkle_root":"639c1a55f00e0224ee3d8e0382628e526e1220703ebd200399b631485ce309cf","previous_hash":"f33b62554714beca3acc16ebdfe1dee434f309186042474c9119533c80f7a019","current_hash":"99e0024745ff72ee552cd06af605d4b0ff1b3043eedc33c2a8d2d7c14a7a740d"}
```

**`sample-corpus` sur l'API, avec l'horloge réelle :**

```text
01-normal-batch.json               attendu accepted                 obtenu 422 clock
02-mixed-security-batch.json       attendu accepted_and_classified  obtenu 422 clock
03-secret-leak-batch.json          attendu accepted_after_redaction obtenu 422 clock
04-invalid-signature-batch.json    attendu 403                      obtenu 403 signature
05-replay-first.json               attendu accepted_once            obtenu 422 clock
06-replay-copy.json                attendu 409                      obtenu 422 clock
07-insufficient-pow-batch.json     attendu 429                      obtenu 429 pow
08-clock-skew-future.json          attendu 422                      obtenu 422 clock
```

**`sample-corpus` à la date des fixtures, par la fonction pure `process_batch` (contrôles 1 à 6) :**

```text
01-normal-batch.json               contrôles 1 à 6 passés   batch_id 9f053821-8646-48ad-8f52-e577e2cbb9ab
02-mixed-security-batch.json       contrôles 1 à 6 passés   batch_id 52c78044-3381-4e4e-8250-d7961b6cd99f
03-secret-leak-batch.json          contrôles 1 à 6 passés   batch_id 5f514dc6-ef82-4b06-9178-16ad98f24fa2
04-invalid-signature-batch.json    403 signature            batch_id 11111111-1111-4111-8111-111111111111
05-replay-first.json               contrôles 1 à 6 passés   batch_id a3413a6e-46f7-41bf-b6fa-2ae1acc7c550
06-replay-copy.json                contrôles 1 à 6 passés   batch_id a3413a6e-46f7-41bf-b6fa-2ae1acc7c550
07-insufficient-pow-batch.json     429 pow                  batch_id f1e38323-d7b3-4c0e-8f88-b6eb9a4e3344
08-clock-skew-future.json          contrôles 1 à 6 passés   batch_id f9770de7-a2f9-483d-a16a-9fd2708bdb46
05 et 06 portent le même batch_id : 06 est refusé en 409 par la contrainte UNIQUE de custody (contrôle 7, en base), démontré en 3 avec des lots régénérés.
```

**`scripts/v1_controles.py --etape 7` :**

```text
cas                                        attendu          obtenu            Δev Δcus Δrej  verdict
structure : champ signature absent         422 structure    422 structure       0    0    1  OK
structure : 0 événement                    422 structure    422 structure       0    0    1  OK
structure : status en texte                422 structure    422 structure       0    0    1  OK
structure : corps non JSON                 422 structure    422 structure       0    0    1  OK
structure : NaN                            422 structure    422 structure       0    0    1  OK
cumul structure + PoW -> structure         422 structure    422 structure       0    0    1  OK
PoW : nonce invalide                       429 pow          429 pow             0    0    1  OK
cumul PoW + hash -> PoW                    429 pow          429 pow             0    0    1  OK
corpus 07 : PoW insuffisant                429 pow          429 pow             0    0    1  OK
hash : lot modifié en route                422 hash         422 hash            0    0    1  OK
cumul hash + autre clé -> hash             422 hash         422 hash            0    0    1  OK
clé : lot signé par une autre clé          403 key          403 key             0    0    1  OK
cumul clé + horloge -> clé                 403 key          403 key             0    0    1  OK
signature : signature d'un autre lot       403 signature    403 signature       0    0    1  OK
cumul signature + horloge -> signature     403 signature    403 signature       0    0    1  OK
corpus 04 : signature invalide             403 signature    403 signature       0    0    1  OK
horloge : -5 min                           422 clock        422 clock           0    0    1  OK
horloge : +5 min                           422 clock        422 clock           0    0    1  OK
corpus 08 : horloge +10 ans                422 clock        422 clock           0    0    1  OK
lot valide (accepté une fois les 7 contrôles codés) 202              202                 0    1    0  OK
rejeu du lot valide                        409 replay       409 replay          0    0    1  OK
rejeu, batch_id en majuscules              409 replay       409 replay          0    0    1  OK

course : 20 copies simultanées du même lot -> 1 x 202, 19 x 409, Δcustody=1, Δrejections=19  OK

objets MinIO avant : n1=0 n2=0 n3=0
objets MinIO après : n1=0 n2=0 n3=0

TOUT EST CONFORME
```

**Difficulté sous charge (2 × 12 000 év/s, 10 s) :**

```text
générateur : 2 x 12000 év/s visés, 10.0 s, difficulté 8, taskset -c 3
  instance 0 : 11988 év/s atteints, 240 lots, codes {'202': 240}, latence client p50=31 p95=188 p99=538 ms
  instance 1 : 11978 év/s atteints, 240 lots, codes {'202': 240}, latence client p50=31 p95=187 p99=537 ms
  total atteint : 23967 év/s ; codes {'202': 480}
serveur hk_ingestion_seconds : 480 lots, p50≈24 ms, p99≈102 ms
CPU de l'API (quota 150 %) : moyenne 63 %, max 95 % sur 26 échantillons de 0,5 s en charge
CPU de l'API par lot : 8576 ms sur 26.5 s pour 480 lots = 17.9 ms/lot (brut : repos, sondes et /metrics compris)

127 relevés. Fenêtre maximale : 29000 événements.
fenêtre > 20 000 pour la première fois à t=18.07 s ; difficulté 8 à t=18.07 s (écart 0.00 s)
dernier relevé à 8 : t=27.13 s ; retour à 6 : t=27.39 s
extrait (t, fenêtre, difficulté) autour des transitions :
  t= 17.48 s  fenêtre=   2000  difficulté=6
  t= 17.75 s  fenêtre=   9000  difficulté=6
  t= 18.07 s  fenêtre=  21000  difficulté=8
  t= 18.37 s  fenêtre=  28000  difficulté=8
  t= 18.64 s  fenêtre=  29000  difficulté=8
  t= 26.61 s  fenêtre=  24500  difficulté=8
  t= 26.87 s  fenêtre=  24500  difficulté=8
  t= 27.13 s  fenêtre=  24000  difficulté=8
  t= 27.39 s  fenêtre=  19500  difficulté=6
  t= 27.66 s  fenêtre=  15500  difficulté=6
  t= 27.92 s  fenêtre=  10000  difficulté=6
```

**Métriques de la partie, sur 15 min :**

```text
sum(increase(hk_logs_received_total[15m]))                     1.745e+06
sum(increase(hk_logs_accepted_total[15m]))                     1.741e+06
sum by (result) (increase(hk_batches_total[15m]))              result=accepted3501 ; result=rejected88.2
sum(increase(hk_ingestion_seconds_count[15m]))                 3501
sum by (result) (increase(hk_pow_validations_total[15m]))      result=accepted3570 ; result=rejected7.016
max_over_time(hk_pow_difficulty[15m])                          8
sum by (cause) (increase(hk_rejections_total[15m]))            cause=structure12.03 ; cause=pow7.016 ; cause=hash4.009 ; cause=key4.009 ; cause=signature7.016 ; cause=clock12.03 ; cause=replay42.09
max_over_time(hk_pow_window_events[15m])                       3.15e+04
```

**Cases « lecture simple » A, B et D**, mêmes requêtes que Grafana. Ce relevé précède la correction des séries 5xx :

```text
A  Événements reçus par seconde                   0
A  Événements enregistrés par seconde             0
A  Temps d'enregistrement (99 %)                  0.1017
A  Événements reçus mais non enregistrés          1160
A  Erreurs du serveur (5xx)                       pas de mesure
A  CPU utilisé (sur 4 vCPU)                       pas de mesure
B  L'API reste debout                             service=api=0
B  Bons événements encore enregistrés (/s)        0
B  Lots refusés faute de calcul anti-abus         7.016
B  Temps d'enregistrement des bons lots (99 %)    0.1017
B  Difficulté exigée (bits)                       =6
B  Redémarrages de conteneurs                     pas de mesure
D  Lots modifiés refusés                          4.009
D  Fausses signatures ou clés refusées            11.02
D  Rejeux refusés                                 42.09
D  Horloges décalées refusées                     12.03
D  Maillons sans signature valide (base)          server=hot:5432=0
D  Refus déclarés = refus enregistrés ?           pas de mesure
```

Tests : `../.venv-api/bin/python -m pytest api/tests -q` : `157 passed`. Ils comprennent les octets identiques à `hklib` (corpus, cas piégés, 2000 valeurs aléatoires) et la racine Merkle identique à `hklib` pour 1 à 500 feuilles. Mesures de charge et de CPU par lot : `docs/V1-mesures.md`.

## Partie 3 — Nettoyer, ranger, prouver

- [ ] aucune IP, aucun `subject_id`, aucun `actor` en clair dans `events`, N1, N2, N3 ni dans `docker compose logs`
- [ ] aucun secret des lots de test ne se retrouve en clair, nulle part
- [ ] chaque lot accepté a 1 ligne `custody`, ses lignes `events` et un objet dans N1, N2 et N3 en moins de 5 s
- [ ] racine Merkle et `current_hash` recalculés à la main identiques aux nôtres
- [ ] après 100 lots envoyés en parallèle, la chaîne n'a aucune branche
- [ ] suppression ou écrasement d'un objet N2/N3 avec le compte root refusé
- [ ] `/storage/status` répond selon le schéma ; zones 3 et 4 de Grafana alimentées
- [ ] tableau de bord G : « secrets suspects restés en clair » reste à 0

## Partie 4 — Détecter et réparer

- [ ] un octet modifié dans un objet N1 : incident en moins de 15 s
- [ ] objet N1 réparé depuis N2 sans action humaine ; incident clos dans l'audit
- [ ] N2 arrêté : ingestion sans `5xx`, N2 indisponible visible dans Grafana en moins de 30 s
- [ ] N2 relancé : objets manquants rattrapés en moins de 2 min
- [ ] âge de la dernière vérification sous 15 s
- [ ] tableaux de bord C et F : toutes les cases de la lecture simple alimentées pendant ces essais

## Partie 5 — Enquêter sans surveiller

- [ ] sans rôle, dossier ou justification : `403` et une ligne d'audit
- [ ] avec les trois en-têtes : résultat masqué, preuve Merkle valide, historique de garde
- [ ] une seule approbation : pas de contenu déchiffré ; deux : contenu déchiffré, audité
- [ ] export massif refusé
- [ ] après effacement : données du sujet illisibles partout, Merkle et chaîne de garde toujours valides
- [ ] l'effacement exige les deux approbations et laisse une preuve consultable
- [ ] chaîne `audit_log` recalculée intacte ; zone 5 de Grafana alimentée
- [ ] tableau de bord G : accès refusés, exports bloqués, personnes effacées, « journal d'audit intact » affichés

## Partie 6 — Tenir la charge et remettre

- [ ] 60 s à 15 000 événements/s : zéro `500`, zéro lot légitime perdu, p99 ≤ 50 ms
- [ ] pic au-delà de 20 000 événements/s : lots légitimes acceptés, PoW invalides refusés en `429`, `/health` en moins d'1 s
- [ ] les 14 métriques obligatoires et les 15 de tableau de bord exposées ; les 5 zones de la War Room avec des données réelles
- [ ] la Synthèse et les 6 tableaux de bord des épreuves alimentés pendant nos essais (aucune case « pas de mesure »)
- [ ] `validate.py --base-url` et `preflight-submission.py --stage final` : PASS
- [ ] archive décompressée dans un dossier neuf : démarre réseau coupé, `healthy` en moins de 5 min
- [ ] `README.md` complet, aucun `.env` ni clé privée dans l'archive
