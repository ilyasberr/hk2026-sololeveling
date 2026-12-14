"""Chaîne de garde : un maillon par lot accepté (SUJET.md, partie 3).

    current_hash = SHA256(previous_hash:batch_id:payload_hash:merkle_root:created_at:source_module:pow_nonce:pow_difficulty)

La tête de chaîne est prise sous un verrou de transaction PostgreSQL : deux lots concurrents,
même dans deux processus, ne peuvent pas avoir le même parent. Le rejeu est tranché ici aussi,
sous le même verrou, puis par la contrainte `custody_batch_id_key` en dernier recours.
"""

from __future__ import annotations

from dataclasses import dataclass

from psycopg import errors

from . import hklib

CHAIN_LOCK_KEY = 2026_0001            # identifiant du verrou consultatif de la chaîne


class Replay(Exception):
    """Ce batch_id a déjà été accepté."""


@dataclass(frozen=True)
class Link:
    batch_id: str              # tel que reçu
    source_module: str
    key_fingerprint: str
    created_at: str            # valeur exacte de l'enveloppe
    event_count: int
    payload_hash: str
    merkle_root: str
    pow_nonce: int
    pow_difficulty: int        # valeur annoncée (docs/V0-decisions.md, 7.3)


async def append(conn, link: Link) -> tuple[str, str]:
    """Ajoute le maillon dans la transaction de l'appelant. Retourne (previous_hash, current_hash).

    Le verrou est relâché au COMMIT ou au ROLLBACK de l'appelant : à appeler en DERNIER dans
    la transaction pour le tenir le moins longtemps possible.
    """
    await conn.execute("SELECT pg_advisory_xact_lock(%s)", (CHAIN_LOCK_KEY,))
    cur = await conn.execute("SELECT 1 FROM custody WHERE batch_id = %s", (link.batch_id,))
    if await cur.fetchone():
        raise Replay
    cur = await conn.execute("SELECT current_hash FROM custody ORDER BY seq DESC LIMIT 1")
    row = await cur.fetchone()
    previous = row[0] if row else hklib.GENESIS_HASH
    current = hklib.custody_hash(previous, link.batch_id, link.payload_hash, link.merkle_root,
                                 link.created_at, link.source_module, link.pow_nonce, link.pow_difficulty)
    try:
        await conn.execute(
            "INSERT INTO custody (batch_id, source_module, key_fingerprint, created_at, event_count,"
            " payload_hash, merkle_root, previous_hash, current_hash, signature_valid, pow_nonce, pow_difficulty)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, true, %s, %s)",
            (link.batch_id, link.source_module, link.key_fingerprint, link.created_at, link.event_count,
             link.payload_hash, link.merkle_root, previous, current, link.pow_nonce, link.pow_difficulty))
    except errors.UniqueViolation as exc:
        if exc.diag.constraint_name == "custody_batch_id_key":
            raise Replay from None
        raise
    return previous, current
