# Message aux organisateurs

*Brouillon du 14 décembre 2026, mis à jour à la fin de V1. Pas encore envoyé.*

> Bonjour,
>
> L'équipe sololeveling a huit questions sur la Phase 1.
>
> 1. **Image MinIO introuvable.** Le kit fige `minio/minio@sha256:a1ea29fa…` (RELEASE.2025-04-22T22-12-26Z). Docker Hub refuse le téléchargement (« pull access denied ») et quay.io ne sert plus cette version. `bundle_tool.py prepare` s'arrête donc sur MinIO, alors que les 8 autres images se récupèrent par empreinte. Pouvez-vous nous fournir le dossier d'images, ou au moins `minio-2025-04-22.tar` ? En attendant, nous développons avec une autre image MinIO déclarée dans notre `.env` local, qui ne sera pas remis.
> 2. **`SHA256SUMS.txt`.** Vous indiquez l'avoir ajouté dans `KIT/generator-dev/`, mais notre copie du kit ne le contient pas. Où pouvons-nous le récupérer ? Et confirmez-vous qu'il faut le placer à la racine du kit, là où `verify-kit.py` le cherche ?
> 3. **Heure limite de remise.** Quelle est l'heure exacte de remise de l'archive et de l'envoi de son SHA-256 ?
> 4. **Recherche par `batch_id`.** Pour `GET /forensics/search?q=<batch_id>`, un lot contient jusqu'à 500 événements, mais `forensic-proof.schema.json` décrit un seul `log`. Quel format attendez-vous : une liste paginée d'objets conformes au schéma (une preuve Merkle par événement, 100 au plus par page), ou un autre ?
> 5. **Altération de l'épreuve C.** L'octet de l'objet N1 est-il modifié par l'API S3 de MinIO, ce qui crée une nouvelle version, ou directement sur le disque du volume `warm-n1` ?
> 6. **`pow_difficulty` dans la chaîne de garde.** La formule de `current_hash` contient `pow_difficulty`. Faut-il y mettre la valeur annoncée dans l'enveloppe, ou la difficulté exigée par le serveur à la réception (6 ou 8) ? Nous avons retenu la valeur annoncée, puisque vous recalculez la chaîne depuis votre propre corpus.
>
> 7. **cAdvisor et Docker récent.** L'image cAdvisor du kit (v0.49.1) parle l'API Docker 1.41. Avec Docker 29.1.3, le démon la refuse (« client version 1.41 is too old ») : cAdvisor ne voit plus aucun conteneur. Les cases « CPU utilisé » (épreuve A) et « Redémarrages de conteneurs » (épreuve B) affichent alors « pas de mesure ». Quelle version de Docker aura la machine du jury ? Si elle est récente, fournirez-vous une autre image cAdvisor, ou pouvons-nous en livrer une ?
> 8. **postgres-exporter limité à 0,05 vCPU.** Avec cette limite, une lecture de l'exportateur prend 0,8 à 2,7 s, et il est bridé sur 87 % des périodes. Le délai de Prometheus étant de 2 s, la cible `postgres` est souvent « down », et la case « Refus déclarés = refus enregistrés ? » (épreuve D) affiche « pas de mesure ». Pouvons-nous ajouter `scrape_timeout: 4s` à ce job dans `prometheus.yml`, ou relever sa limite de CPU en la retirant à un autre service ?
>
> Merci,
> L'équipe sololeveling
