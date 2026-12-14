# V0 : décisions figées

*14 décembre 2026. Proposition à valider en équipe avant V1.*

## 1. Mesure CPU d'un lot de 500

Commande : `../.venv-api/bin/python bench/bench_cpu.py <lot.json> 300`. Un seul cœur, mêmes versions de bibliothèques que le conteneur (`cryptography` 45.0.4). Lot `mixed` du générateur, 500 événements, 219 Ko.

| Étape | Médiane (ms) |
| --- | ---: |
| `json.loads` du corps | 3,1 |
| `canonical_json(logs)` | 2,8 |
| `payload_hash` (recanonise) | 2,7 |
| `verify_signature` (recanonise) | 2,9 |
| `merkle_leaves` (500 canonisations) | 5,1 |
| `merkle_root` | 0,5 |
| masquage, 10 regex sur `free_text` et `action` | 4,5 |
| pseudonymes HMAC, 4 × 500 sans cache | 6,1 |
| AES-GCM par sujet, 500 chiffrements | 3,3 |
| sérialisation et SHA-256 de l'objet | 1,7 |
| PoW, chargement de clé, déballage de clé | < 0,1 |
| **Total naïf** | **32,6** |
| **Chemin optimisé** | **16 à 20** |

Le chemin optimisé :

- canonise chaque événement **une seule fois** ; les mêmes octets donnent `payload_hash`, signature et feuilles (`"[" + ",".join(...) + "]"` est identique à `canonical_json(logs)`, vérifié par une assertion) ;
- met les pseudonymes en cache : sujets, acteurs et IP se répètent ;
- passe un préfiltre unique avant les regex de masquage.

**Lecture.** À 15 000 événements/s, soit 30 lots/s, la version naïve occupe un cœur entier ; la version optimisée en occupe 50 à 60 %. S'y ajoutent l'insertion en base, HTTP et la réplication. L'épreuve B ajoute environ 3 à 5 ms de lecture et de contrôle de structure par lot refusé.

## 2. Nombre de processus

**Décision révisée avant V1 (voir partie 7) : 1 worker d'abord, 2 seulement si la mesure l'exige.** Un seul processus Python plafonne à un cœur à cause du GIL, ce qui laisse peu de marge pour le p99 et l'épreuve B. Le tableau ci-dessous décrit ce qu'il faudrait faire pour passer à 2 workers.

Ce qu'imposerait le passage à 2 workers :

| État partagé | Solution |
| --- | --- |
| Fenêtre PoW glissante d'1 s | Compteurs par tranches de 100 ms dans une mémoire partagée (`/dev/shm`) commune aux deux workers |
| Tête de la chaîne de garde | `pg_advisory_xact_lock` dans la transaction d'insertion |
| Rejeu | `custody.batch_id UNIQUE` (déjà dans 001) |
| Tâches de fond (réplication, vérificateur, surveillance) | Un seul worker leader, élu par `pg_try_advisory_lock` sur une connexion dédiée |
| Métriques Prometheus | Mode multiprocessus de `prometheus_client` (`PROMETHEUS_MULTIPROC_DIR`) |

Le socle n'est pas prêt pour plusieurs processus : registre Prometheus d'un seul processus, `storage_watch` et `db_watch` lancés par chaque worker, pas de `--workers` dans le `CMD` du Dockerfile.

## 3. Schéma

Voir `db/migrations/002_equipe.sql`. Rien n'est retiré de 001.

- `events.pii_enc`, `events.key_ref` : données personnelles chiffrées par sujet, pour le déchiffrement contrôlé ; vidées à l'effacement.
- `events_leaf_hash` : recherche forensique par hash d'événement.
- `subject_keys.key_ref` : référence publiable de la clé, citée dans la preuve d'effacement.
- `archive_queue` : état de réplication par lot, écrit dans la même transaction que `events` et `custody`. Elle porte le hash attendu de l'objet.
- `erasures` : preuves d'effacement sans donnée personnelle.

La suppression d'index inutiles (`events_action`, `events_event_type`) est reportée à V5, après mesure.

## 4. Objet archivé

Clé `batches/<batch_id>.json` sur N1, N2 et N3. Octets = `canonical_json` de l'objet ci-dessous. Le hash attendu vaut le SHA-256 de ces octets exacts.

```json
{
  "format": "hk2026-archive/1",
  "batch": {
    "batch_id": "…", "created_at": "valeur exacte reçue", "source_module": "…",
    "key_fingerprint": "…", "signature": "…", "payload_hash": "…", "merkle_root": "…",
    "previous_hash": "…", "current_hash": "…", "pow_nonce": 0, "pow_difficulty": 6,
    "event_count": 500
  },
  "events": [
    {
      "leaf_index": 0, "leaf_hash": "…", "log_id": "…", "timestamp": "…",
      "source_type": "http", "source_node": "…", "event_type": "…",
      "action": "masqué", "status": 200,
      "src_ip_pseudo": "…", "dst_ip_pseudo": "…", "subject_pseudo": "…", "actor_pseudo": "…",
      "key_ref": "…", "pii_enc": "base64(nonce || chiffré || tag)"
    }
  ]
}
```

- `pii_enc` chiffre en AES-256-GCM, avec la clé du sujet et `log_id` comme donnée associée : `{src_ip, dst_ip, subject_id, actor, free_text masqué}`.
- Le `free_text`, même masqué, n'apparaît **pas en clair** dans l'archive. Après effacement, rien de lisible ne reste pour ce sujet.
- L'objet est une **projection déterministe des lignes `events`** du lot. On peut donc le reconstruire depuis Hot si l'API tombe avant la première copie.

Le manifeste `batches/<batch_id>.manifest.json`, sur N2 et N3 uniquement, contient : `batch_id`, `leaves` (500 hash hex), `merkle_root`, `payload_hash`, `object_key`, `object_sha256`, `current_hash`.

## 5. Interfaces entre modules

| Module (`api/app/`) | Responsable | Fonctions exposées |
| --- | --- | --- |
| `ingest.py` | A | `check(raw: bytes, ip) -> Accepted \| Rejected(code, cause, batch_id)` ; les 7 contrôles dans l'ordre |
| `powwindow.py` | A | `add(n_events) -> required_bits`, `current() -> (window_events, bits)` |
| `privacy.py` | B | `mask(text) -> (text, {kind: n})`, `pseudo(value) -> str`, `KeyStore.dek(subject_pseudo)`, `seal(dek, dict, log_id) -> bytes`, `open_(…)` |
| `custody.py` | C | `append(conn, meta) -> (previous_hash, current_hash)` dans la transaction de l'appelant |
| `archive.py` | C | `build_object(batch_meta, rows) -> bytes`, `Replicator` (leader), `storage_status()` |
| `integrity.py` | C | `Verifier` (leader), `verify_now()` |
| `audit.py` | D | `append(conn, action, result, role, case_id, reason, details) -> current_hash`, `verify_chain()` |
| `forensics.py` | D | `search(q, headers) -> réponse forensic-proof` |

Règles communes : aucune donnée reçue dans un message d'erreur ou un log ; requêtes paramétrées uniquement.

## 6. Constats de V0

- `verify-kit.py` échoue : `SHA256SUMS.txt` est absent de notre copie du kit. Les organisateurs disent l'avoir mis dans `KIT/generator-dev/`, mais il n'y est pas chez nous, ni ailleurs sur le disque. Une fois récupéré, il va à la racine du kit (`Phase 1 HK_2026/SHA256SUMS.txt`), là où `verify-kit.py` le cherche.
- **MinIO n'est plus distribué publiquement** : ni Docker Hub ni quay.io ne servent `minio/minio@sha256:a1ea29fa…`. Les 8 autres images ont été récupérées par empreinte. Le dossier d'images des organisateurs est indispensable.
- `remettre.py` n'exclut pas `.claude/`, et le préflight signale `.claude/settings.local.json` (chemin personnel). Il faudra le sortir du dossier avant la remise.
- Les venvs de développement vivent **hors** du dossier remis (`../.venv-api`, `../.venv-tools`) : le préflight refuse les liens de `.venv/`.
- Le détecteur Grafana de secrets lit `events.content_masked` : il faut écrire `password=[SECRET:password]`, avec un crochet juste après `=`.

## 7. Décisions validées avant V1

*14 décembre 2026, après relecture de `PLAN.md`, `main.py` et `hklib.py`.*

### 7.1 Critère de fin de V1 avec le corpus

Les 8 lots de `sample-corpus` sont datés du 15 janvier 2026 (le lot 08, de 2036). Avec l'horloge réelle, le contrôle de fraîcheur (6) passe avant le rejeu (7). Résultat constaté hors ligne avec `hklib` :

| Lot | Attendu par `manifest.json` | Obtenu avec l'horloge réelle |
| --- | --- | --- |
| 01, 02, 03, 05 | accepté | `422` (horloge) |
| 06, rejeu | `409` | `422` (horloge) |
| 04 | `403` | `403` (signature) |
| 07 | `429` | `429` (PoW) |
| 08 | `422` | `422` (horloge) |

**Décision.** Aucun interrupteur ne désactive le contrôle d'horloge : le rendu lit exactement les noms de `.env.example`, et un mode de test ressemblerait à du code qui détecte le jury. V1 est fini quand :

- les lots 04, 07 et 08 du corpus reçoivent `403`, `429` et `422` ;
- chaque cas est prouvé avec des lots régénérés à l'heure courante (`--created-at now`) : lot valide `202`, rejeu du même lot `409`, horloge ±5 min `422`, autre clé `403`, lot modifié `422`, défauts cumulés tranchés par le premier contrôle raté ;
- après chaque refus, `events` et `custody` n'ont pas bougé et `rejections` a une ligne de plus.

### 7.2 Nombre de processus

**Décision : 1 worker Uvicorn en V1**, avec le chemin optimisé (chaque événement canonisé une seule fois). On passe à 2 workers seulement si la mesure de charge l'exige (p99 > 50 ms ou CPU saturé). La partie 2 reste valable comme plan de passage.

Pour ne pas fermer la porte, l'état partagé est déjà conçu pour plusieurs processus :

- la tête de chaîne est prise sous `pg_advisory_xact_lock` ;
- le rejeu est tranché par la contrainte `custody_batch_id_key`.

Seule la fenêtre PoW reste en mémoire du processus.

### 7.3 `pow_difficulty` dans la chaîne de garde

**Décision : on prend la valeur annoncée** dans l'enveloppe. Elle sert dans `custody_hash` et dans `custody.pow_difficulty`. Le jury recalcule la chaîne depuis son propre corpus : il ne connaît que la valeur annoncée. La difficulté exigée par le serveur à cet instant est publiée par `hk_pow_difficulty`. La question est posée aux organisateurs.
