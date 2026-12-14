"""V1 : les 7 contrôles de POST /ingest/batch, constatés contre l'API en marche.

Pour chaque cas : code HTTP et cause attendus, puis ce que la base CONSTATE
(Δ events, Δ custody, Δ rejections). Un refus doit laisser exactement +1 rejection et rien d'autre.
En fin de passage : nombre d'objets dans N1, N2, N3 avant et après (doit être inchangé).

Usage, depuis le dossier d'équipe (le générateur du kit doit être à côté) :
    python scripts/v1_controles.py --etape 7
`--etape K` : contrôles 1 à K codés. Un cas qui raterait un contrôle après K doit recevoir 501.
"""

from __future__ import annotations

import argparse
import base64
import importlib.util
import json
import random
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

TEAM = Path(__file__).resolve().parents[1]
KIT = TEAM.parent / "Phase 1 HK_2026" / "KIT"
spec = importlib.util.spec_from_file_location("gen", KIT / "generator-dev" / "hk2026_generator.py")
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)

DEV_KEY = gen.derive_dev_private_key()
OTHER_KEY = ec.generate_private_key(ec.SECP256R1())


def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def fresh(count: int = 10, created_at: datetime | None = None, key=DEV_KEY) -> dict:
    return gen.generate_batch(seed=random.getrandbits(48), count=count, scenario="mixed",
                              created_at=created_at or now(), difficulty=6, private_key=key)


def resign(batch: dict, key=DEV_KEY) -> dict:
    """Recalcule hash, clé, signature et PoW après une modification."""
    canonical = gen.canonical_json(batch["logs"])
    batch["payload_hash"] = gen.sha256_hex(canonical)
    batch["public_key"], _ = gen.public_key_fields(key)
    batch["signature"] = base64.b64encode(key.sign(canonical, ec.ECDSA(hashes.SHA256()))).decode()
    batch["pow_nonce"], _ = gen.find_pow(batch["pow_challenge"], batch["payload_hash"], 6)
    return batch


def bad_pow(batch: dict) -> dict:
    batch["pow_nonce"] = gen.find_invalid_pow_nonce(batch["pow_challenge"], batch["payload_hash"], 6)
    return batch


def tamper(batch: dict) -> dict:
    batch["logs"][0]["status"] = 599 if batch["logs"][0]["status"] != 599 else 598
    return batch


def corpus(name: str) -> dict:
    return json.loads((KIT / "sample-corpus" / name).read_text(encoding="utf-8"))


def psql(sql: str) -> str:
    cmd = ["docker", "compose", "exec", "-T", "hot", "sh", "-c",
           f'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tA -F "|" -c "{sql}"']
    return subprocess.run(cmd, cwd=TEAM, capture_output=True, text=True, check=True).stdout.strip()


def counts() -> tuple[int, int, int]:
    out = psql("SELECT (SELECT count(*) FROM events), (SELECT count(*) FROM custody), (SELECT count(*) FROM rejections)")
    return tuple(int(x) for x in out.split("|"))


MINIO_COUNT = """
import os
from minio import Minio
hosts = {"n1": "warm-n1:9000", "n2": "cold-n2:9000", "n3": "cold-n3:9000"}
out = []
for node, host in hosts.items():
    client = Minio(host, os.environ["HK_MINIO_ROOT_USER"], os.environ["HK_MINIO_ROOT_PASSWORD"], secure=False)
    out.append(f"{node}={sum(1 for _ in client.list_objects('logs', recursive=True, include_version=True))}")
print(" ".join(out))
"""


def minio_counts() -> str:
    return subprocess.run(["docker", "compose", "exec", "-T", "api", "python", "-c", MINIO_COUNT],
                          cwd=TEAM, capture_output=True, text=True, check=True).stdout.strip()


def send(url: str, payload) -> tuple[int, dict]:
    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        body = error.read()
        try:
            return error.code, json.loads(body)
        except ValueError:
            return error.code, {"raw": body[:200].decode(errors="replace")}


def build_cases() -> list[tuple[str, int, int, str | None, object]]:
    """(nom, contrôle qui tranche, code, cause, lot)."""
    t = now()
    valid = fresh()
    multi_struct_pow = bad_pow(fresh())
    multi_struct_pow["logs"][0]["status"] = "200"
    sig_other = fresh()
    sig_other["signature"] = fresh()["signature"]
    sig_clock = fresh(created_at=t - timedelta(minutes=5))
    sig_clock["signature"] = fresh()["signature"]
    return [
        ("structure : champ signature absent", 1, 422, "structure", {k: v for k, v in fresh().items() if k != "signature"}),
        ("structure : 0 événement", 1, 422, "structure", {**fresh(), "logs": []}),
        ("structure : status en texte", 1, 422, "structure", (lambda b: (b["logs"][1].update(status="200"), b)[1])(fresh())),
        ("structure : corps non JSON", 1, 422, "structure", b"{pas du json"),
        ("structure : NaN", 1, 422, "structure", json.dumps(fresh()).replace('"status": ', '"status": NaN, "x": ', 1).encode()),
        ("cumul structure + PoW -> structure", 1, 422, "structure", multi_struct_pow),
        ("PoW : nonce invalide", 2, 429, "pow", bad_pow(fresh())),
        ("cumul PoW + hash -> PoW", 2, 429, "pow", bad_pow(tamper(fresh()))),
        ("corpus 07 : PoW insuffisant", 2, 429, "pow", corpus("07-insufficient-pow-batch.json")),
        ("hash : lot modifié en route", 3, 422, "hash", tamper(fresh())),
        ("cumul hash + autre clé -> hash", 3, 422, "hash", tamper(fresh(key=OTHER_KEY))),
        ("clé : lot signé par une autre clé", 4, 403, "key", fresh(key=OTHER_KEY)),
        ("cumul clé + horloge -> clé", 4, 403, "key", fresh(key=OTHER_KEY, created_at=t - timedelta(minutes=5))),
        ("signature : signature d'un autre lot", 5, 403, "signature", sig_other),
        ("cumul signature + horloge -> signature", 5, 403, "signature", sig_clock),
        ("corpus 04 : signature invalide", 5, 403, "signature", corpus("04-invalid-signature-batch.json")),
        ("horloge : -5 min", 6, 422, "clock", fresh(created_at=t - timedelta(minutes=5))),
        ("horloge : +5 min", 6, 422, "clock", fresh(created_at=t + timedelta(minutes=5))),
        ("corpus 08 : horloge +10 ans", 6, 422, "clock", corpus("08-clock-skew-future.json")),
        ("lot valide (accepté une fois les 7 contrôles codés)", 7, 202, None, valid),
        ("rejeu du lot valide", 7, 409, "replay", valid),
        ("rejeu, batch_id en majuscules", 7, 409, "replay", {**valid, "batch_id": valid["batch_id"].upper()}),
    ]


def race(url: str, copies: int = 20) -> int:
    """Le même lot envoyé N fois en même temps : exactement un 202, les autres 409, un seul maillon."""
    import concurrent.futures
    batch = fresh()
    before = counts()
    with concurrent.futures.ThreadPoolExecutor(copies) as pool:
        codes = sorted(code for code, _ in pool.map(lambda _: send(url, batch), range(copies)))
    time.sleep(0.5)
    d_cus = counts()[1] - before[1]
    d_rej = counts()[2] - before[2]
    ok = codes == [202] + [409] * (copies - 1) and d_cus == 1 and d_rej == copies - 1
    print(f"\ncourse : {copies} copies simultanées du même lot -> "
          f"{codes.count(202)} x 202, {codes.count(409)} x 409, Δcustody={d_cus}, Δrejections={d_rej}  "
          f"{'OK' if ok else 'ÉCHEC'}")
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:19443/ingest/batch")
    parser.add_argument("--etape", type=int, default=7, help="contrôles codés : 1 à 7")
    args = parser.parse_args()

    minio_before = minio_counts()
    failures = 0
    print(f"{'cas':42} {'attendu':16} {'obtenu':16} {'Δev':>4} {'Δcus':>4} {'Δrej':>4}  verdict")
    for name, step, code, cause, payload in build_cases():
        if step > args.etape:
            code, cause = 501, None
        before = counts()
        got_code, body = send(args.url, payload)
        time.sleep(0.5)                       # les refus sont écrits par paquets toutes les 0,2 s
        after = counts()
        d_ev, d_cus, d_rej = (a - b for a, b in zip(after, before))
        if code == 202:
            expected_deltas = (d_ev, 1, 0)    # V1 : custody seulement ; events arrive en V2
        elif code == 501:
            expected_deltas = (0, 0, 0)
        else:
            expected_deltas = (0, 0, 1)
        ok = got_code == code and body.get("cause") == cause and (d_ev, d_cus, d_rej) == expected_deltas
        failures += not ok
        exp = f"{code} {cause or ''}".strip()
        got = f"{got_code} {body.get('cause') or ''}".strip()
        print(f"{name:42} {exp:16} {got:16} {d_ev:>4} {d_cus:>4} {d_rej:>4}  {'OK' if ok else 'ÉCHEC'}")
    if args.etape >= 7:
        failures += race(args.url)
    minio_after = minio_counts()
    print(f"\nobjets MinIO avant : {minio_before}\nobjets MinIO après : {minio_after}")
    failures += minio_before != minio_after
    print(f"\n{'TOUT EST CONFORME' if not failures else f'{failures} écart(s)'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
