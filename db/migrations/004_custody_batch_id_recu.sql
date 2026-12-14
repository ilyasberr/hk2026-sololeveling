-- HK 2026 : garder le batch_id TEL QUE REÇU dans custody (équipe sololeveling).
--
-- custody.batch_id est de type uuid : PostgreSQL le range en minuscules. Or current_hash porte
-- sur la chaîne reçue : un batch_id envoyé en majuscules ne pourrait pas être recalculé depuis la
-- base. On garde donc aussi la chaîne exacte.
-- custody.batch_id (uuid UNIQUE) reste l'arbitre du rejeu : le même lot renvoyé avec une autre
-- casse est bien un rejeu (409).

ALTER TABLE custody ADD COLUMN IF NOT EXISTS batch_id_received text;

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
    OUT o_locked_at     double precision,
    OUT o_wait_ms       double precision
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

    INSERT INTO custody (batch_id, batch_id_received, source_module, key_fingerprint, created_at, event_count,
                         payload_hash, merkle_root, previous_hash, current_hash, signature_valid, pow_nonce,
                         pow_difficulty)
    VALUES (p_batch_id::uuid, p_batch_id, p_source_module, p_key_fingerprint, p_created_at, p_event_count,
            p_payload_hash, p_merkle_root, o_previous_hash, o_current_hash, true, p_pow_nonce, p_pow_difficulty);
END;
$$;
