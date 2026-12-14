"""Chaîne de garde : un maillon par lot accepté (SUJET.md, partie 3).

    current_hash = SHA256(previous_hash:batch_id:payload_hash:merkle_root:created_at:source_module:pow_nonce:pow_difficulty)

Le maillon est calculé et inséré par la fonction SQL `custody_append` (migration 003), sous un
verrou de transaction PostgreSQL : deux lots concurrents, même dans deux processus, ne peuvent
pas avoir le même parent.

Pourquoi dans la base : mesuré sous charge, le verrou pris côté client restait détenu 34 à 43 ms
(médiane) pour une fraction de milliseconde de travail, car la transaction attendait son tour
dans la boucle d'événements entre ses allers-retours. Ici, BEGIN, les insertions de l'appelant,
l'appel de la fonction et COMMIT partent dans UN SEUL message : aucun aller-retour client ni
passage par la boucle d'événements pendant que le verrou est tenu.

Le rejeu est tranché par la contrainte `custody_batch_id_key` (batch_id UNIQUE), seule arbitre.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass

from psycopg import AsyncClientCursor, errors, pq

APPEND_SQL = (
    "SELECT o_previous_hash, o_current_hash, o_locked_at, o_wait_ms"
    " FROM custody_append(%s, %s, %s, %s, %s, %s, %s, %s, %s)")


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


@dataclass(frozen=True)
class Recorded:
    previous_hash: str
    current_hash: str
    lock_wait_ms: float        # attente du verrou, mesurée dans la base
    lock_hold_ms: float        # de la prise du verrou à la fin du COMMIT, mesuré dans la base


class LockStats:
    """Écrit une synthèse du verrou toutes les `every` mesures dans les logs de l'API.

    Uniquement des durées : aucune donnée reçue.
    """

    def __init__(self, every: int = 100) -> None:
        self.every = every
        self.wait_ms: list[float] = []
        self.hold_ms: list[float] = []

    def add(self, recorded: Recorded) -> None:
        self.wait_ms.append(recorded.lock_wait_ms)
        self.hold_ms.append(recorded.lock_hold_ms)
        if len(self.wait_ms) < self.every:
            return

        def q(values: list[float], p: float) -> float:
            return sorted(values)[min(len(values) - 1, int(len(values) * p))]

        print(f"verrou_custody n={len(self.wait_ms)}"
              f" attente_ms p50={statistics.median(self.wait_ms):.1f} p99={q(self.wait_ms, .99):.1f} max={max(self.wait_ms):.1f}"
              f" detention_ms p50={statistics.median(self.hold_ms):.1f} p99={q(self.hold_ms, .99):.1f} max={max(self.hold_ms):.1f}",
              flush=True)
        self.wait_ms.clear()
        self.hold_ms.clear()


async def record(pool, link: Link, statements: Sequence[tuple[str, tuple]] = (), timeout: float = 5) -> Recorded:
    """Une transaction en UN SEUL message : BEGIN ; `statements` ; maillon EN DERNIER ; COMMIT.

    Pourquoi un seul message : en mode pipeline, `await conn.execute()` rend la main à la boucle
    d'événements après l'envoi, et le COMMIT ne part qu'au tour suivant de la coroutine. Sous
    charge, ce tour arrive des dizaines de ms plus tard, et le verrou reste tenu pendant ce temps
    (mesuré : 46 à 57 ms en médiane). Envoyée d'un bloc, la transaction est enchaînée par le serveur
    sans attendre le client : le verrou n'est tenu que le temps du travail en base.

    `statements` : insertions de l'appelant (V2 : events, file d'archivage), liées côté client par
    psycopg (échappement sûr, jamais de concaténation de données). Lève Replay si batch_id est déjà
    dans custody : rien n'est alors écrit, insertions de l'appelant comprises.
    """
    params = (link.batch_id, link.source_module, link.key_fingerprint, link.created_at, link.event_count,
              link.payload_hash, link.merkle_root, link.pow_nonce, link.pow_difficulty)
    async with pool.connection(timeout=timeout) as conn:
        await conn.set_autocommit(True)
        try:
            cur = AsyncClientCursor(conn)
            parts = ["BEGIN"]
            parts += [cur.mogrify(sql, args) for sql, args in statements]
            parts.append(cur.mogrify(APPEND_SQL, params))                  # en dernier : verrou tenu jusqu'au COMMIT
            parts.append("COMMIT")
            parts.append("SELECT extract(epoch FROM clock_timestamp())::float8")   # heure base juste après le COMMIT
            try:
                await cur.execute(";\n".join(parts))
            except errors.UniqueViolation as exc:
                await conn.execute("ROLLBACK")
                if exc.diag.constraint_name == "custody_batch_id_key":
                    raise Replay from None
                raise
            except BaseException:
                if conn.info.transaction_status != pq.TransactionStatus.IDLE:
                    await conn.execute("ROLLBACK")
                raise
            rows = []
            while True:
                if cur.description is not None:
                    rows.append(await cur.fetchone())
                if not cur.nextset():
                    break
        finally:
            await conn.set_autocommit(False)
    (previous, current, locked_at, wait_ms), (committed_at,) = rows
    return Recorded(previous, current, wait_ms, (committed_at - locked_at) * 1000)
