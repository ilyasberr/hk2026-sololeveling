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

- [ ] un lot valide du générateur est accepté (`202`)
- [ ] chaque lot fautif de `sample-corpus` reçoit le code attendu
- [ ] un lot qui cumule plusieurs défauts reçoit le code du premier contrôle raté
- [ ] un lot signé correctement mais avec une autre clé est refusé en `403`
- [ ] un rejeu est refusé en `409`, un lot décalé de 5 min en `422`
- [ ] après chaque refus : aucune ligne dans `events` ni `custody`, aucun objet MinIO, une ligne dans `rejections`
- [ ] au-delà de 20 000 événements/s, `hk_pow_difficulty` passe à 8 en moins de 2 s, puis revient à 6
- [ ] les 6 métriques de la partie, `hk_rejections_total{cause}` et `hk_pow_window_events` bougent dans Grafana
- [ ] tableaux de bord A, B et D : aucune case « pas de mesure » dans la lecture simple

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
