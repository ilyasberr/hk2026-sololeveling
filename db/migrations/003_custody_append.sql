-- HK 2026 : chaînage de garde dans la base, en un seul aller-retour (V1, équipe sololeveling).
--
-- Pourquoi : mesuré sous charge (scripts/mesure_charge.py), le verrou de chaîne pris côté
-- client était détenu 34 à 43 ms en médiane pour une fraction de milliseconde de travail : entre
-- ses 4 allers-retours, la transaction attendait son tour dans la boucle d'événements de l'API.
-- Ici, prendre le verrou, lire la tête, calculer le hash et insérer tient dans UN appel.
--
-- Contrat :
--   - à appeler EN DERNIER dans la transaction de l'appelant : pg_advisory_xact_lock n'est
--     relâché qu'au COMMIT ou au ROLLBACK ;
--   - le rejeu n'est PAS testé ici : la contrainte custody_batch_id_key (batch_id UNIQUE) reste
--     l'arbitre ; sa violation remonte à l'appelant, qui répond 409 et annule toute la transaction ;
--   - current_hash = SHA256(previous:batch_id:payload_hash:merkle_root:created_at:source_module:pow_nonce:pow_difficulty),
--     sur les chaînes TELLES QUE REÇUES, en UTF-8 : identique à hklib.custody_hash (vérifié).

CREATE OR REPLACE FUNCTION custody_append(
    p_batch_id        text,
    p_source_module   text,
    p_key_fingerprint text,
    p_created_at      text,
    p_event_count     integer,
    p_payload_hash    text,
    p_merkle_root     text,
    p_pow_nonce       bigint,
    p_pow_difficulty  integer,
    OUT o_previous_hash text,
    OUT o_current_hash  text,
    OUT o_locked_at     double precision,   -- epoch (s) de la prise du verrou, pour la mesure
    OUT o_wait_ms       double precision    -- attente du verrou, mesurée dans la base
)
LANGUAGE plpgsql
AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(20260001);
    o_locked_at := extract(epoch FROM clock_timestamp());
    o_wait_ms   := extract(epoch FROM clock_timestamp() - statement_timestamp()) * 1000;

    SELECT c.current_hash INTO o_previous_hash FROM custody AS c ORDER BY c.seq DESC LIMIT 1;
    o_previous_hash := coalesce(o_previous_hash, repeat('0', 64));

    o_current_hash := encode(sha256(convert_to(
        o_previous_hash || ':' || p_batch_id || ':' || p_payload_hash || ':' || p_merkle_root || ':' ||
        p_created_at || ':' || p_source_module || ':' || p_pow_nonce::text || ':' || p_pow_difficulty::text,
        'UTF8')), 'hex');

    INSERT INTO custody (batch_id, source_module, key_fingerprint, created_at, event_count, payload_hash,
                         merkle_root, previous_hash, current_hash, signature_valid, pow_nonce, pow_difficulty)
    VALUES (p_batch_id::uuid, p_source_module, p_key_fingerprint, p_created_at, p_event_count, p_payload_hash,
            p_merkle_root, o_previous_hash, o_current_hash, true, p_pow_nonce, p_pow_difficulty);
END;
$$;
