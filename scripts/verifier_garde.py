"""Racines Merkle et chaîne de garde recalculées À LA MAIN avec hklib, contre l'API en marche.

1. Envoie des lots de tailles variées (1, 2, 3, 37 : niveaux impairs, 500), plus des lots aux
   champs inhabituels (batch_id en majuscules, created_at avec décalage et fractions de seconde,
   source_module accentué), et compare merkle_root et current_hash de la réponse avec hklib.
2. Relit toute la table custody et recalcule chaque maillon depuis le premier.

Usage, depuis le dossier d'équipe :  python scripts/verifier_garde.py
"""

from __future__ import annotations

import json
import random
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

TEAM = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TEAM / "api"))
sys.path.insert(0, str(TEAM / "scripts"))
from app import hklib  # noqa: E402
from v1_controles import DEV_KEY, fresh, psql, resign  # noqa: E402

URL = "http://localhost:19443/ingest/batch"


def send(batch: dict) -> tuple[int, dict]:
    request = urllib.request.Request(URL, data=json.dumps(batch, ensure_ascii=False).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


def tricky() -> list[tuple[str, dict]]:
    upper = fresh(count=5)
    upper["batch_id"] = upper["batch_id"].upper()
    offset = fresh(count=4)
    local = datetime.now(timezone.utc).astimezone().replace(microsecond=123456)
    offset["created_at"] = local.isoformat()                      # ex. 2026-12-14T19:40:00.123456+01:00
    accent = fresh(count=6)
    accent["source_module"] = "générateur-été"
    accent["logs"][0]["free_text"] = "Échec d’authentification — « test »"
    return [("batch_id en majuscules", upper),
            ("created_at décalé + fractions", offset),
            ("source_module et texte accentués", resign(accent, DEV_KEY))]


def main() -> int:
    failures = 0
    cases = [(f"{n} événement(s)", fresh(count=n)) for n in (1, 2, 3, 37, 500)] + tricky()
    print(f"{'lot':36} {'code':>4}  merkle_root  current_hash")
    for name, batch in cases:
        code, body = send(batch)
        root = hklib.merkle_root(hklib.merkle_leaves(batch["logs"]))
        if code != 202:
            print(f"{name:36} {code:>4}  (refusé : {body.get('cause')})")
            failures += 1
            continue
        expected = hklib.custody_hash(body["previous_hash"], batch["batch_id"], batch["payload_hash"], root,
                                      batch["created_at"], batch["source_module"], batch["pow_nonce"],
                                      batch["pow_difficulty"])
        ok_root, ok_cur = root == body["merkle_root"], expected == body["current_hash"]
        failures += not (ok_root and ok_cur)
        print(f"{name:36} {code:>4}  {'identique' if ok_root else 'DIFFÉRENT':11}  {'identique' if ok_cur else 'DIFFÉRENT'}"
              f"   {body['current_hash'][:16]}…")

    # batch_id_received (migration 004) : chaîne exacte reçue ; absente des maillons antérieurs à 004.
    rows = psql("SELECT seq, coalesce(batch_id_received, batch_id::text), payload_hash, merkle_root, created_at,"
                " source_module, pow_nonce, pow_difficulty, previous_hash, current_hash,"
                " (batch_id_received IS NOT NULL)::int FROM custody ORDER BY seq").splitlines()
    previous, broken, exact = hklib.GENESIS_HASH, 0, 0
    for line in rows:
        seq, batch_id, payload, root, created, module, nonce, difficulty, prev, current, received = line.split("|")
        exact += int(received)
        # Avant 004, seule la forme uuid (minuscules) était gardée : on essaie aussi les majuscules.
        candidates = {batch_id} if received == "1" else {batch_id, batch_id.upper()}
        if prev != previous or not any(
                hklib.custody_hash(prev, b, payload, root, created, module, int(nonce), int(difficulty)) == current
                for b in candidates):
            broken += 1
        previous = current
    distinct = len({line.split("|")[8] for line in rows}) == len(rows)
    print(f"\nchaîne relue en base : {len(rows)} maillons ({exact} avec le batch_id exact reçu), {broken} rupture(s),"
          f" previous_hash tous distincts : {distinct}")
    failures += broken + (not distinct)
    print("TOUT EST CONFORME" if not failures else f"{failures} écart(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    random.seed()
    sys.exit(main())
