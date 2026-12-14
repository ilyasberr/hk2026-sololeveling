# Plan HK 2026 Phase 1 : découpage en versions

*14 décembre 2026*

## Principes et architecture

Chaque version se termine par une archive remettable. Un rendu qui ne démarre pas chez le jury ne peut pas être sélectionné.

- **Garder le socle** (Python, FastAPI, `hklib`) sans réécriture.
- **Répondre vite** : le `202` part après l'écriture dans TimescaleDB. Les trois MinIO sont servis ensuite, en moins de 5 s.
- **Pas de nouveau service** : les limites du compose totalisent déjà 4 vCPU. Les tâches de fond vivent dans `api`.
- **Mesurer la charge dès V1**, pas seulement à la fin. L'objectif est un p99 ≤ 50 ms à 15 000 événements/s.

```mermaid
flowchart TD
    R["POST /ingest/batch"] --> C["7 contrôles dans l'ordre : structure, PoW, hash, clé, signature, horloge, rejeu"]
    C -- échec --> X["Refus : une ligne dans rejections, rien d'autre"]
    C --> P["Préparation en mémoire : Merkle sur le reçu, masquage, pseudonymes, chiffrement par sujet"]
    P --> T["Une transaction TimescaleDB : events + custody + file d'archivage"]
    T --> OK["Réponse 202"]
    T -- tâche de fond --> N1["N1 versionné"]
    T -- tâche de fond --> N2["N2 WORM"]
    T -- tâche de fond --> N3["N3 WORM"]
    V["Vérificateur : compare N1 à custody"] -. répare depuis N2 .-> N1
```

## Vue d'ensemble des versions

Les heures sont comptées depuis le départ (H). La durée totale est de 14 h 30.

| Version | Début | Fin |
| --- | --- | --- |
| V0 · Socle et décisions | H+0 | H+1:00 |
| V1 · Porte d'entrée | H+1:00 | H+4:00 |
| V2 · Chaîne de preuve | H+4:00 | H+7:30 |
| V3 · Résilience | H+7:30 | H+9:30 |
| V4 · Vie privée et enquête | H+9:30 | H+12:00 |
| V5 · Charge et remise | H+12:00 | H+13:45 |
| Marge | H+13:45 | H+14:30 |

**Jalon à H+7:30 :** première archive testée hors ligne.

L'ordre suit le départage du règlement : authenticité et intégrité (V1 à V3), puis vie privée (V4), puis performance (V5).

## Détail de chaque version

Une version est finie quand ses critères sont constatés et notés dans `PREUVES.md`. On pose alors un tag git.

### V0 · Socle et décisions (H+0 à H+1)

- Vérifier le kit, charger les images, créer le dossier d'équipe, démarrer les 12 services.
- Figer ensemble le schéma (`002_….sql`), le format de l'objet archivé et les interfaces entre modules.
- Mesurer le coût CPU d'un lot de 500 (lecture, JSON canonique, signature, Merkle, masquage). Décider ensuite du nombre de processus.
- **Fini quand** : `/health` est `healthy`, les tests `hklib` passent, un lot du générateur reçoit `501`.

### V1 · Porte d'entrée (H+1 à H+4)

- Les 7 contrôles dans l'ordre : `422`, `429`, `422`, `403`, `403`, `422`, `409`.
- Fenêtre glissante d'1 s pour la difficulté 6 ou 8 bits.
- Table `rejections` et métriques des épreuves A, B et D.
- En parallèle, hors de l'API : modules de masquage et de chiffrement, avec leurs tests.
- **Fini quand** : les lots fautifs du corpus reçoivent le bon code, et aucun refus n'écrit dans `events`, `custody` ou MinIO.

### V2 · Chaîne de preuve (H+4 à H+7:30)

- Minimiser, masquer les secrets, pseudonymiser par HMAC, chiffrer par sujet.
- Merkle sur le lot reçu, puis chaîne de garde sérialisée (verrou en base).
- Une seule transaction : `events`, `custody`, file d'archivage. Le rejeu est tranché par `batch_id UNIQUE`.
- Réplication en tâche de fond vers N1, N2, N3, puis `/storage/status`.
- Ébauches en parallèle : vérificateur d'intégrité et journal d'audit.
- **Fini quand** : 100 lots parallèles donnent une chaîne sans branche, trois objets en moins de 5 s, aucun identifiant ni secret en clair.
- **Jalon** : fabriquer l'archive, la décompresser ailleurs, la démarrer réseau coupé.

### V3 · Résilience (H+7:30 à H+9:30)

- Vérificateur toutes les 10 s au plus, hash attendu pris dans `custody`.
- Réparation de N1 depuis N2, après avoir vérifié la copie N2. Incident et audit.
- Panne N2 : délais courts, file séparée, rattrapage automatique.
- `/integrity/status`, `/integrity/verify`, `hk_chain_valid{chain="custody"}`.
- **Fini quand** : une altération est détectée et réparée en moins de 15 s ; N2 coupé ne produit aucun `5xx` et rattrape en moins de 2 min.

### V4 · Vie privée et enquête (H+9:30 à H+12)

- `/forensics/search` : 3 en-têtes, résultat masqué, preuve Merkle, double approbation, limite d'export.
- Journal d'audit chaîné, `/audit/access`, `hk_chain_valid{chain="audit"}`.
- Crypto-effacement : détruire la clé, vider son cache, nettoyer les lignes Hot du sujet.
- **Fini quand** : les points de la partie 5 et le tableau de bord G passent, et les chaînes restent valides après effacement.

### V5 · Charge et remise (H+12 à H+13:45)

- 60 s à 15 000 événements/s, puis pic au-delà de 20 000 avec des preuves de travail invalides.
- Ajuster : insertion par `COPY`, index inutiles, taille du pool, nombre de processus.
- `README.md`, `PREUVES.md` entièrement coché, `validate.py`, `preflight --stage final`, `remettre.py`.
- **Fini quand** : l'archive démarre réseau coupé, sans `500`, avec un p99 ≤ 50 ms, et son SHA-256 est envoyé.

## Pièges repérés dans le kit

Ces points viennent de la lecture du sujet et du socle. Rien n'a été exécuté : les risques de performance restent à mesurer.

| Piège | Parade |
| --- | --- |
| La fonction `todo()` de `main.py` déclenche le contrôle « TODO » du préflight final | La supprimer en fin de V4 et ne jamais écrire ce mot dans le code |
| Une validation qui convertit les types change le hash | Calculer hash, signature et Merkle sur le JSON reçu, tel quel |
| `ingestion_seconds` ≤ 50 ms avec 500 événements par lot et 1,5 vCPU | Calculs lourds mesurés dès V0, MinIO hors du chemin de réponse |
| N2 arrêté : les appels MinIO bloquent et ralentissent `/health` | Délais et nombre d'essais courts, un pool de threads par nœud |
| La file d'archivage grossit pendant la panne N2 | Libérer les octets dès qu'une copie vérifiée existe, puis rattraper depuis elle |
| Relire tous les objets en SHA-256 toutes les 10 s devient trop lourd | Listing de tous (version, ETag) à chaque passage, SHA-256 des récents et rotation sur les anciens |
| Des secrets sous d'autres formes que les 5 du générateur | Tester JSON, URL, Basic, JWT seul, URI avec mot de passe, PEM multiligne, champs autres que `free_text` |
| Cibler le marqueur `HKDEV` pour masquer | Interdit : détecter la forme des secrets, jamais le corpus |
| Une erreur `422` ou un log SQL recopie le contenu reçu | Messages d'erreur génériques, requêtes paramétrées, relire `docker compose logs` |
| Après effacement, la table `events` reste lisible | Vider le contenu des lignes du sujet ; les archives WORM restent intactes |
| Des événements arrivent pour un sujet déjà effacé | Ne pas recréer sa clé ; ne plus stocker ses données personnelles |

Le masquage doit produire `password=[SECRET:password]` : le détecteur Grafana tolère le crochet, pas une valeur en clair.

## Équipe, coupes, questions ouvertes

La répartition suppose 4 personnes. À 3, les rôles C et D fusionnent ; à 5, la cinquième prend les tests, la charge et les preuves.

| Personne | V0 à V2 | V3 à V5 |
| --- | --- | --- |
| A · ingestion | 7 contrôles, PoW, transaction | Charge et performance |
| B · vie privée | Masquage, pseudonymes, chiffrement | Effacement, déchiffrement contrôlé |
| C · stockage | Schéma, réplication, `/storage/status` | Intégrité, réparation, panne N2 |
| D · preuves | Tests, métriques, journal d'audit | Recherche forensique, `PREUVES.md`, remise |

**En cas de retard, couper dans cet ordre :**

1. Les ajouts au tableau de bord War Room.
2. La pagination et les filtres avancés de `/audit/access`.
3. L'optimisation au-delà des objectifs du sujet.

On ne coupe jamais les trois règles : refus sans trace, aucun secret en clair, fonctionnement hors ligne sans intervention.

**À demander aux organisateurs :**

- [ ] Quelle est l'heure limite de remise ?
- [ ] Pour une recherche par `batch_id`, quel format attendre avec plusieurs événements ? Le schéma montre un seul `log`.
- [ ] L'altération de l'épreuve C passe-t-elle par l'API MinIO ou par le disque ?

Le règlement autorise les assistants IA s'ils sont déclarés dans le `README.md`. Chaque membre doit pouvoir expliquer n'importe quelle partie du code.
