"""Réception des lots : les 7 contrôles de SUJET.md (partie 2), dans l'ordre.

    1 structure 422 · 2 PoW 429 · 3 hash 422 · 4 clé 403 · 5 signature 403 · 6 horloge 422 · 7 rejeu 409

Règles tenues ici :
  - on lit les octets reçus et on les décode avec `json.loads`, sans conversion de type :
    hash, signature et feuilles Merkle portent sur le JSON reçu ;
  - au premier contrôle raté, rien n'est écrit dans `events`, `custody` ni MinIO ; seule une
    preuve minimale part dans `rejections` (jamais le contenu du lot) ;
  - les messages d'erreur sont génériques : ils ne recopient rien de ce qui a été reçu.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from . import custody, hklib

MAX_BODY_BYTES = 8 * 1024 * 1024      # 500 événements de 4 096 caractères tiennent largement
MAX_EVENTS = 500
MAX_POW_NONCE = 2**63 - 1             # custody.pow_nonce est un bigint

CLOCK_TOLERANCE_SECONDS = 120         # « à moins de 120 s » : strictement inférieur
POW_WINDOW_SECONDS = 1.0
POW_THRESHOLD_EVENTS = 20_000         # au-delà (strictement), 8 bits ; sinon 6
POW_BITS_NORMAL = 6
POW_BITS_HIGH = 8

ENVELOPE_KEYS = frozenset({
    "batch_id", "created_at", "source_module", "public_key", "payload_hash", "signature",
    "pow_challenge", "pow_nonce", "pow_difficulty", "logs"})
EVENT_KEYS = frozenset({
    "log_id", "timestamp", "source_type", "source_node", "src_ip", "dst_ip", "subject_id",
    "actor", "action", "status", "free_text", "event_type"})
SOURCE_TYPES = frozenset({"http", "ssh", "db"})
EVENT_TYPES = frozenset({"normal", "ddos", "brute_force", "sqli", "secret_leak"})

UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
B64_RE = re.compile(r"[A-Za-z0-9+/]+={0,2}")
HEX64_RE = re.compile(r"[0-9a-f]{64}")
# RFC 3339 « date-time » : fuseau obligatoire (Z ou ±hh:mm).
DATETIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})")

MESSAGES = {
    "structure": "lot mal formé",
    "pow": "preuve de travail insuffisante",
    "hash": "empreinte du contenu incorrecte",
    "key": "clé non autorisée",
    "signature": "signature invalide",
    "clock": "horodatage hors de la fenêtre autorisée",
    "replay": "lot déjà accepté",
}


class Rejected(Exception):
    def __init__(self, code: int, cause: str) -> None:
        super().__init__(cause)
        self.code = code
        self.cause = cause


# --- canonicalisation ----------------------------------------------------------------
# Même résultat que hklib.canonical_json (clés triées, « , » et « : » sans espace, accents non
# échappés, NaN refusé), mais l'encodeur C de la bibliothèque standard est construit UNE fois au
# lieu d'une fois par événement (json.dumps le reconstruit à chaque appel). Mesuré : 6,5 -> 4,0 ms
# pour 500 événements. Octets identiques à hklib : vérifiés par api/tests/test_ingest.py.
# Repli sur hklib si le module C de json est absent.

from json import encoder as _json_encoder  # noqa: E402

if _json_encoder.c_make_encoder is not None:
    _CANON_ITER = _json_encoder.c_make_encoder(
        None, None, _json_encoder.encode_basestring, None, ":", ",", True, False, False)
    # arguments : markers, default, encoder, indent, key_sep, item_sep, sort_keys, skipkeys, allow_nan

    def canonical_event(value: Any) -> bytes:
        return "".join(_CANON_ITER(value, 0)).encode("utf-8")
else:  # pragma: no cover - CPython fournit toujours _json
    canonical_event = hklib.canonical_json


# --- contrôle 1 : structure ---------------------------------------------------------

def _no_constant(_name: str) -> Any:
    raise ValueError("NaN et Infinity sont refusés")


def _is_str(value: Any, low: int, high: int) -> bool:
    return type(value) is str and low <= len(value) <= high


def _is_int(value: Any) -> bool:
    return type(value) is int          # exclut bool (sous-classe d'int) et float


_uuid_match = UUID_RE.fullmatch
_datetime_match = DATETIME_RE.fullmatch
_fromisoformat = datetime.fromisoformat


def parse_datetime(value: Any) -> datetime | None:
    """Date RFC 3339 avec fuseau, réellement valide (pas de 30 février ni de seconde 60)."""
    if type(value) is not str or _datetime_match(value) is None:
        return None
    try:
        parsed = _fromisoformat(value)
    except ValueError:
        try:                                            # « t » et « z » minuscules permis par RFC 3339
            parsed = _fromisoformat(value.replace("t", "T").replace("z", "Z"))
        except ValueError:
            return None
    return parsed if parsed.tzinfo is not None else None


def _events_ok(logs: list) -> bool:
    """Schéma event.schema.json, en ligne : une seule fonction pour 500 événements (mesuré : 5,2 -> ~3 ms)."""
    keys, source_types, event_types = EVENT_KEYS, SOURCE_TYPES, EVENT_TYPES
    for e in logs:
        if type(e) is not dict or e.keys() != keys:
            return False
        v = e["log_id"]
        if type(v) is not str or _uuid_match(v) is None:
            return False
        if parse_datetime(e["timestamp"]) is None:
            return False
        v = e["source_type"]
        if type(v) is not str or v not in source_types:
            return False
        v = e["event_type"]
        if type(v) is not str or v not in event_types:
            return False
        v = e["status"]
        if type(v) is not int or not 0 <= v <= 599:
            return False
        v = e["source_node"]
        if type(v) is not str or not 1 <= len(v) <= 64:
            return False
        v = e["src_ip"]
        if type(v) is not str or not 2 <= len(v) <= 45:
            return False
        v = e["dst_ip"]
        if type(v) is not str or not 2 <= len(v) <= 45:
            return False
        v = e["subject_id"]
        if type(v) is not str or not 1 <= len(v) <= 128:
            return False
        v = e["actor"]
        if type(v) is not str or not 1 <= len(v) <= 128:
            return False
        v = e["action"]
        if type(v) is not str or not 1 <= len(v) <= 512:
            return False
        v = e["free_text"]
        if type(v) is not str or len(v) > 4096:
            return False
    return True


def decode_body(raw: bytes) -> Any:
    """Décode le corps ; None s'il n'est pas du JSON acceptable."""
    if len(raw) > MAX_BODY_BYTES:
        return None
    try:
        return json.loads(raw, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return None


def check_structure(body: Any, raw: bytes) -> datetime:
    """Contrôle 1 (schémas batch et event). Retourne `created_at` décodé."""
    if type(body) is not dict or body.keys() != ENVELOPE_KEYS:
        raise Rejected(422, "structure")
    created_at = parse_datetime(body["created_at"])
    logs = body["logs"]
    if not (
        type(body["batch_id"]) is str and _uuid_match(body["batch_id"])
        and created_at is not None
        and _is_str(body["source_module"], 1, 64)
        and _is_str(body["public_key"], 80, 1024) and B64_RE.fullmatch(body["public_key"])
        and type(body["payload_hash"]) is str and HEX64_RE.fullmatch(body["payload_hash"])
        and _is_str(body["signature"], 80, 256) and B64_RE.fullmatch(body["signature"])
        and _is_str(body["pow_challenge"], 8, 128)
        and _is_int(body["pow_nonce"]) and 0 <= body["pow_nonce"] <= MAX_POW_NONCE
        and _is_int(body["pow_difficulty"]) and body["pow_difficulty"] in (6, 8)
        and type(logs) is list and 1 <= len(logs) <= MAX_EVENTS
        and _events_ok(logs)
    ):
        raise Rejected(422, "structure")
    # Un « \uD800 » isolé passe json.loads mais ne s'encode pas en UTF-8 : la canonicalisation
    # échouerait plus loin. On ne paie ce contrôle que si le corps contient un échappement \uD...
    if b"\\ud" in raw or b"\\uD" in raw:
        try:
            hklib.canonical_json(body)
        except UnicodeEncodeError:
            raise Rejected(422, "structure") from None
    return created_at


# --- contrôle 2 : preuve de travail ------------------------------------------------

def required_pow_bits(window_events_including_batch: int) -> int:
    return POW_BITS_HIGH if window_events_including_batch > POW_THRESHOLD_EVENTS else POW_BITS_NORMAL


def check_pow(body: dict, required_bits: int) -> None:
    """Contrôle 2 : PoW sur le payload_hash ANNONCÉ, à la difficulté exigée par le serveur.

    `pow_difficulty` annoncé par le client n'entre pas dans la décision.
    """
    if not hklib.pow_ok(body["pow_challenge"], body["payload_hash"], body["pow_nonce"], required_bits):
        raise Rejected(429, "pow")


# --- contrôle 3 : hash du contenu --------------------------------------------------

def check_payload_hash(body: dict) -> tuple[list[bytes], bytes]:
    """Contrôle 3 : SHA-256 du tableau `logs` canonique = `payload_hash` annoncé.

    Chaque événement est canonisé UNE fois. `canonical_json(logs)` vaut exactement
    `"[" + ",".join(canonical_json(e)) + "]"` (séparateurs sans espace) : les mêmes octets
    servent ensuite à la signature (contrôle 5) et aux feuilles Merkle.
    """
    canon = [canonical_event(event) for event in body["logs"]]
    payload = b"[" + b",".join(canon) + b"]"
    if hashlib.sha256(payload).hexdigest() != body["payload_hash"]:
        raise Rejected(422, "hash")
    return canon, payload


# --- contrôles 4 et 5 : clé et signature ------------------------------------------------

def check_key(body: dict, trusted_fingerprint: str) -> str:
    """Contrôle 4 : la clé de l'enveloppe n'est pas une autorité ; seule compte son empreinte.

    Elle doit valoir HK_GENERATOR_KEY_FINGERPRINT (SHA-256 hex des octets DER).
    Un base64 mal paddé lève binascii.Error (sous-classe de ValueError) : refus 403.
    """
    try:
        fingerprint = hklib.key_fingerprint(body["public_key"])
    except ValueError:
        raise Rejected(403, "key") from None
    if not trusted_fingerprint or not hmac.compare_digest(fingerprint, trusted_fingerprint):
        raise Rejected(403, "key")
    return fingerprint


def check_signature(body: dict, payload: bytes) -> None:
    """Contrôle 5 : ECDSA P-256/SHA-256 (DER, Base64) sur les octets du tableau `logs` canonique.

    Même calcul que hklib.verify_signature, sur les octets déjà produits au contrôle 3. La clé n'est
    chargée qu'après le contrôle 4 : ses octets ont alors l'empreinte de confiance. Pas de cache :
    le chargement coûte ~0,01 ms et la fonction reste sans état.
    """
    try:
        key = hklib.load_public_key(body["public_key"])
    except Exception:  # noqa: BLE001 - clé non P-256 ou illisible : jamais un 500
        raise Rejected(403, "signature") from None
    try:
        key.verify(base64.b64decode(body["signature"], validate=True), payload, ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError):
        raise Rejected(403, "signature") from None


# --- contrôle 6 : fraîcheur ----------------------------------------------------------

def check_clock(created_at: datetime, now: datetime | None = None) -> None:
    """Contrôle 6 : `created_at` à moins de 120 s de l'horloge du serveur, passé ou futur."""
    now = datetime.now(timezone.utc) if now is None else now
    if not abs((created_at - now).total_seconds()) < CLOCK_TOLERANCE_SECONDS:
        raise Rejected(422, "clock")


# --- Merkle ------------------------------------------------------------------------------

def merkle_root(leaves: list[bytes]) -> str:
    """Même règle que hklib.merkle_root (niveau impair : dernier hash dupliqué), sur les feuilles
    déjà calculées, sans copie de liste par niveau. Identique à hklib : vérifié par les tests."""
    sha256 = hashlib.sha256
    level = leaves
    while len(level) > 1:
        if len(level) & 1:
            level = [*level, level[-1]]
        pairs = iter(level)
        level = [sha256(left + right).digest() for left, right in zip(pairs, pairs)]
    return level[0].hex()


# --- traitement lourd d'un lot : fonction pure ------------------------------------------

@dataclass(frozen=True)
class Outcome:
    """Résultat de process_batch : petit, sans référence au lot reçu, sérialisable (pickle)."""
    received: int                       # événements comptés dans la fenêtre PoW
    required_bits: int
    pow_checked: bool                   # le contrôle 2 a-t-il été évalué ?
    code: int                           # 0 = contrôles 1 à 6 passés ; sinon code du refus
    cause: str | None
    batch_id: str | None                # seulement s'il a la forme d'un UUID (preuve de refus)
    source_module: str                  # pour le pseudonyme de l'expéditeur ; "" si inconnu
    link: custody.Link | None           # maillon à écrire si code == 0


def process_batch(raw: bytes, window_events_before: int, trusted_fingerprint: str,
                  now: datetime | None = None) -> Outcome:
    """Contrôles 1 à 6 et racine Merkle. Fonction pure : octets et scalaires en entrée, aucun état
    global, aucune métrique, aucune base. Peut être déplacée telle quelle dans un pool de processus.

    `window_events_before` : événements déjà dans la fenêtre d'1 s. La difficulté exigée en découle,
    lot courant compris (SUJET.md, partie 2) : c'est pourquoi elle est calculée ici, une fois la
    taille du lot connue, et pas passée en entrée.
    Le contrôle 7 (rejeu) se fait en base, par l'appelant.
    """
    body = decode_body(raw)
    received = len(body["logs"]) if type(body) is dict and type(body.get("logs")) is list else 0
    required_bits = required_pow_bits(window_events_before + received)
    batch_id, source_module, pow_checked = None, "", False
    if type(body) is dict:
        if type(body.get("batch_id")) is str and _uuid_match(body["batch_id"]):
            batch_id = body["batch_id"]
        if type(body.get("source_module")) is str:
            source_module = body["source_module"][:64]
    try:
        created_at = check_structure(body, raw)                      # 1
        pow_checked = True
        check_pow(body, required_bits)                               # 2
        canon, payload = check_payload_hash(body)                    # 3
        fingerprint = check_key(body, trusted_fingerprint)           # 4
        check_signature(body, payload)                               # 5
        check_clock(created_at, now)                                 # 6
    except Rejected as rejected:
        return Outcome(received, required_bits, pow_checked, rejected.code, rejected.cause,
                       batch_id, source_module, None)
    sha256 = hashlib.sha256
    link = custody.Link(
        batch_id=body["batch_id"], source_module=body["source_module"], key_fingerprint=fingerprint,
        created_at=body["created_at"], event_count=len(canon), payload_hash=body["payload_hash"],
        merkle_root=merkle_root([sha256(c).digest() for c in canon]),
        pow_nonce=body["pow_nonce"], pow_difficulty=body["pow_difficulty"])
    return Outcome(received, required_bits, True, 0, None, batch_id, source_module, link)


# --- fenêtre glissante de la preuve de travail -------------------------------------

class PowWindow:
    """Événements reçus pendant la dernière seconde (tous les lots, refusés compris)."""

    def __init__(self) -> None:
        self._entries: deque[tuple[float, int]] = deque()
        self._total = 0

    def _prune(self, now: float) -> None:
        limit = now - POW_WINDOW_SECONDS
        while self._entries and self._entries[0][0] <= limit:
            self._total -= self._entries.popleft()[1]

    def add(self, events: int, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self._prune(now)
        if events:
            self._entries.append((now, events))
            self._total += events

    def current(self, now: float | None = None) -> tuple[int, int]:
        """(événements dans la fenêtre, bits exigés)."""
        self._prune(time.monotonic() if now is None else now)
        bits = POW_BITS_HIGH if self._total > POW_THRESHOLD_EVENTS else POW_BITS_NORMAL
        return self._total, bits


# --- preuves minimales des refus ------------------------------------------------------

class RejectionLog:
    """Tampon des lignes `rejections`, écrit par paquets pour tenir un flot de faux lots."""

    MAX_BUFFER = 100_000

    def __init__(self) -> None:
        self._rows: list[tuple[str | None, str, str, int]] = []
        self.dropped = 0

    def add(self, batch_id: str | None, sender_pseudo: str, cause: str, code: int) -> None:
        if len(self._rows) >= self.MAX_BUFFER:
            self.dropped += 1
            return
        self._rows.append((batch_id, sender_pseudo, cause, code))

    async def flush(self, pool) -> None:
        if not self._rows:
            return
        rows, self._rows = self._rows, []
        try:
            async with pool.connection(timeout=2) as conn:
                async with conn.cursor() as cur:
                    async with cur.copy("COPY rejections (batch_id, sender_pseudo, cause, http_code) FROM STDIN") as copy:
                        for row in rows:
                            await copy.write_row(row)
        except Exception:  # noqa: BLE001 - base indisponible : on remet les lignes en tête du tampon
            self._rows = rows + self._rows
            del self._rows[self.MAX_BUFFER:]

    async def run(self, pool, interval: float = 0.2) -> None:
        while True:
            await asyncio.sleep(interval)
            await self.flush(pool)


# --- enveloppe avec état : fenêtre, métriques, base ---------------------------------------

class Ingestor:
    def __init__(self, settings, metrics, pool=None) -> None:
        self.settings = settings
        self.pool = pool
        self.metrics = metrics
        self.window = PowWindow()
        self.rejections = RejectionLog()
        self.lock_stats = custody.LockStats()

    def publish_window(self) -> None:
        events, bits = self.window.current()
        self.metrics.pow_window_events.set(events)
        self.metrics.pow_difficulty.set(bits)

    async def run_gauges(self, interval: float = 0.2) -> None:
        """La difficulté doit redescendre à 6 après un pic, même sans nouveau lot."""
        while True:
            self.publish_window()
            await asyncio.sleep(interval)

    def _reject(self, outcome: Outcome, client_ip: str, code: int, cause: str) -> tuple[int, dict]:
        sender = hklib.pseudonym(self.settings.hmac_key, f"{outcome.source_module}|{client_ip}")
        self.rejections.add(outcome.batch_id, sender, cause, code)
        self.metrics.rejections.labels(cause=cause).inc()
        self.metrics.batches.labels(result="rejected").inc()
        return code, {"status": "rejected", "cause": cause, "detail": MESSAGES[cause]}

    async def handle(self, raw: bytes, client_ip: str) -> tuple[int, dict]:
        started = time.perf_counter()          # le corps est déjà entièrement reçu
        events_before, _ = self.window.current()
        outcome = process_batch(raw, events_before, self.settings.generator_key_fingerprint)
        self.window.add(outcome.received)
        self.publish_window()
        self.metrics.logs_received.inc(outcome.received)
        if outcome.pow_checked:
            pow_ok = outcome.cause != "pow"
            self.metrics.pow_validations.labels(result="accepted" if pow_ok else "rejected").inc()
        if outcome.code:
            return self._reject(outcome, client_ip, outcome.code, outcome.cause)
        link = outcome.link
        try:
            recorded = await custody.record(self.pool, link)                 # 7 (rejeu : batch_id UNIQUE)
        except custody.Replay:
            return self._reject(outcome, client_ip, 409, "replay")
        except Exception:  # noqa: BLE001 - base indisponible : rien n'est écrit, le client peut réessayer
            self.metrics.batches.labels(result="error").inc()
            return 503, {"status": "error", "detail": "stockage indisponible"}

        self.lock_stats.add(recorded)
        self.metrics.ingestion_seconds.observe(time.perf_counter() - started)
        self.metrics.logs_accepted.inc(link.event_count)
        self.metrics.batches.labels(result="accepted").inc()
        return 202, {"status": "accepted", "batch_id": link.batch_id, "event_count": link.event_count,
                     "merkle_root": link.merkle_root, "previous_hash": recorded.previous_hash,
                     "current_hash": recorded.current_hash}
