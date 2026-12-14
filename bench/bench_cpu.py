"""V0 : coût CPU d'un lot de 500 événements, étape par étape, sur un seul cœur.

Usage : .venv/bin/python bench/bench_cpu.py <lot.json> [itérations]
Le masquage et le chiffrement sont des maquettes représentatives (nombre de regex,
une opération AES-GCM par événement) : ils servent à dimensionner, pas à livrer.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
from app import hklib  # noqa: E402
from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: E402

SECRET_PATTERNS = [
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)\b(password|passwd|pwd|pass)\s*[=:]\s*\S+"),
    re.compile(r"(?i)\b(cookie|set-cookie)\s*:\s*[^\n]+"),
    re.compile(r"(?i)\b(api[_-]?key|apikey|secret|token|access[_-]?key)\s*[=:]\s*\S+"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"),
    re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s@/]+@"),
    re.compile(r"(?i)\bbasic\s+[A-Za-z0-9+/=]{8,}"),
    re.compile(r"\b(sk|pk|rk)_(live|test)_[A-Za-z0-9]{8,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
]


def mask(text: str) -> str:
    for pattern in SECRET_PATTERNS:
        text = pattern.sub("[SECRET]", text)
    return text


def timed(fn, n):
    samples = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t) * 1000)
    samples.sort()
    return statistics.median(samples), samples[int(len(samples) * 0.99) - 1]


def main() -> None:
    path = Path(sys.argv[1])
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 200
    raw = path.read_bytes()
    batch = json.loads(raw)
    logs = batch["logs"]
    key = hklib.load_public_key(batch["public_key"])
    hmac_key = b"bench-hmac-key"
    deks = {}
    for e in logs:
        deks.setdefault(e["subject_id"], AESGCM(os.urandom(32)))
    kek = AESGCM(os.urandom(32))
    wrapped = kek.encrypt(b"\0" * 12, os.urandom(32), b"subject")

    def pseudos():
        for e in logs:
            for f in ("src_ip", "dst_ip", "subject_id", "actor"):
                hmac.new(hmac_key, e[f].encode(), hashlib.sha256).hexdigest()

    def encrypt():
        for e in logs:
            blob = json.dumps({k: e[k] for k in ("subject_id", "actor", "src_ip", "dst_ip", "free_text")}).encode()
            deks[e["subject_id"]].encrypt(os.urandom(12), blob, e["log_id"].encode())

    steps = {
        "json.loads (corps 500)": lambda: json.loads(raw),
        "canonical_json(logs)": lambda: hklib.canonical_json(logs),
        "payload_hash": lambda: hklib.payload_hash(logs),
        "pow_ok": lambda: hklib.pow_ok(batch["pow_challenge"], batch["payload_hash"], batch["pow_nonce"], 6),
        "load_public_key": lambda: hklib.load_public_key(batch["public_key"]),
        "verify_signature (recanonise)": lambda: hklib.verify_signature(key, logs, batch["signature"]),
        "merkle_leaves (500 canonisations)": lambda: hklib.merkle_leaves(logs),
        "merkle_root": (lambda leaves: lambda: hklib.merkle_root(leaves))(hklib.merkle_leaves(logs)),
        "masquage 10 regex x (free_text+action)": lambda: [mask(e["free_text"]) + mask(e["action"]) for e in logs],
        "pseudonymes HMAC (4 x 500)": pseudos,
        "chiffrement AES-GCM par sujet (500)": encrypt,
        "unwrap clé sujet (x1, KEK)": lambda: kek.decrypt(b"\0" * 12, wrapped, b"subject"),
        "json.dumps objet archivé": lambda: json.dumps(logs).encode(),
        "sha256 objet archivé": (lambda b: lambda: hashlib.sha256(b).hexdigest())(json.dumps(logs).encode()),
    }
    total = 0.0
    print(f"lot : {path.name}, {len(logs)} événements, {len(raw)} octets, {n} itérations\n")
    print(f"{'étape':42} {'médiane ms':>11} {'p99 ms':>8}")
    for name, fn in steps.items():
        med, p99 = timed(fn, n)
        if name not in ("unwrap clé sujet (x1, KEK)", "load_public_key"):
            total += med
        print(f"{name:42} {med:11.2f} {p99:8.2f}")
    print(f"\n{'total par lot (médianes, hors cache clé)':42} {total:11.2f}")
    print(f"lots/s sur 1 cœur : {1000 / total:.0f}  ->  événements/s : {1000 / total * len(logs):.0f}")

    # Chemin optimisé : chaque événement est canonisé UNE fois. Les mêmes octets servent au
    # payload_hash, à la signature et aux feuilles Merkle (canonical_json(liste) == "[" + ",".join + "]").
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    prefilter = re.compile(r"(?i)bearer|basic|pass|pwd|cookie|key|secret|token|private|eyJ|://|_live_|_test_|AKIA")
    pseudo_cache: dict[str, str] = {}
    sig = base64.b64decode(batch["signature"])

    def fast():
        body = json.loads(raw)
        events = body["logs"]
        canon = [hklib.canonical_json(e) for e in events]
        payload = b"[" + b",".join(canon) + b"]"
        assert hashlib.sha256(payload).hexdigest() == batch["payload_hash"]
        key.verify(sig, payload, ec.ECDSA(hashes.SHA256()))
        hklib.merkle_root([hashlib.sha256(c).digest() for c in canon])
        for e in events:
            for f in ("src_ip", "dst_ip", "subject_id", "actor"):
                v = e[f]
                if v not in pseudo_cache:
                    pseudo_cache[v] = hmac.new(hmac_key, v.encode(), hashlib.sha256).hexdigest()
            t = e["free_text"]
            if prefilter.search(t):
                mask(t)
        encrypt()
        json.dumps(events).encode()

    assert b"[" + b",".join(hklib.canonical_json(e) for e in logs) + b"]" == hklib.canonical_json(logs)
    med, p99 = timed(fast, n)
    print(f"\n{'CHEMIN OPTIMISÉ complet':42} {med:11.2f} {p99:8.2f}")
    print(f"lots/s sur 1 cœur : {1000 / med:.0f}  ->  événements/s : {1000 / med * len(logs):.0f}")


if __name__ == "__main__":
    main()
