-- HK 2026 : ajouts de l'équipe sololeveling au schéma 001 (figé en V0).
-- Rien n'est retiré de 001 : Grafana et postgres-exporter lisent ses tables et colonnes.
-- Appliqué sur une base neuve uniquement : docker compose down -v puis up.

-- Hot : données personnelles du lot, chiffrées par la clé du sujet (AES-256-GCM).
-- Permet le déchiffrement contrôlé (deux approbations) sans relire les archives.
-- Vidé (NULL), ainsi que content_masked, lors d'un crypto-effacement.
ALTER TABLE events ADD COLUMN IF NOT EXISTS pii_enc bytea;   -- nonce (12 o) || texte chiffré || tag
ALTER TABLE events ADD COLUMN IF NOT EXISTS key_ref text;    -- référence de la clé du sujet (subject_keys.key_ref)

-- Recherche forensique par hash d'événement (feuille Merkle) : q = leaf_hash.
CREATE INDEX IF NOT EXISTS events_leaf_hash ON events (leaf_hash);

-- Clés de données par sujet : une référence publiable, sans donnée personnelle,
-- citée dans la preuve d'effacement.
ALTER TABLE subject_keys ADD COLUMN IF NOT EXISTS key_ref text UNIQUE;

-- File d'archivage : écrite dans la MÊME transaction que events et custody.
-- Les octets de l'objet restent en mémoire dans l'API ; la file ne garde que l'état.
-- Si l'API redémarre avant la première copie, l'objet est reconstruit depuis Hot
-- (l'objet archivé est une projection déterministe des lignes events du lot).
CREATE TABLE IF NOT EXISTS archive_queue (
    batch_id      uuid        PRIMARY KEY REFERENCES custody (batch_id),
    object_key    text        NOT NULL,            -- batches/<batch_id>.json
    object_sha256 text        NOT NULL,            -- hash attendu, source de vérité du vérificateur
    object_size   integer     NOT NULL,
    pending       text[]      NOT NULL DEFAULT '{n1,n2,n3}',   -- nœuds pas encore écrits et vérifiés
    attempts      integer     NOT NULL DEFAULT 0,
    next_try_at   timestamptz NOT NULL DEFAULT now(),
    enqueued_at   timestamptz NOT NULL DEFAULT now(),
    done_at       timestamptz
);
CREATE INDEX IF NOT EXISTS archive_queue_todo ON archive_queue (next_try_at) WHERE done_at IS NULL;

-- Preuves d'effacement consultables, sans donnée personnelle.
CREATE TABLE IF NOT EXISTS erasures (
    id             bigserial   PRIMARY KEY,
    at             timestamptz NOT NULL DEFAULT now(),
    subject_pseudo text        NOT NULL UNIQUE,    -- HMAC(HK_HMAC_KEY, subject_id)
    key_ref        text,                           -- clé détruite (NULL si le sujet n'avait aucune clé)
    hot_rows_wiped integer     NOT NULL DEFAULT 0,
    audit_seq      bigint                          -- ligne audit_log correspondante
);
