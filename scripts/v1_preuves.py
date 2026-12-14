"""Preuves de la partie 2 (V1), rejouables : sortie brute à coller dans PREUVES.md.

    ../.venv-tools/bin/python scripts/v1_preuves.py

1. un lot valide du générateur, réponse complète ;
2. les 8 lots de sample-corpus sur l'API (horloge réelle), puis à la date des fixtures par la
   fonction pure process_batch (précondition du manifest : « fixture time accepted ») ;
3. scripts/v1_controles.py --etape 7 (cumuls, autre clé, rejeu, ±5 min, aucune trace, course) ;
4. trace de hk_pow_window_events / hk_pow_difficulty pendant une charge de 2 x 12 000 év/s ;
5. les métriques de la partie, et chaque case « lecture simple » des tableaux A, B et D, évaluées
   par Prometheus (même requête que Grafana, $__range = 15m).
"""
from __future__ import annotations

import json
import random
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

TEAM = Path(__file__).resolve().parents[1]
KIT = TEAM.parent / "Phase 1 HK_2026" / "KIT"
GENERATOR = KIT / "generator-dev" / "hk2026_generator.py"
CORPUS = KIT / "sample-corpus"
API = "http://localhost:19443"
PROM = "http://localhost:19300/api/datasources/proxy/uid/hk-prometheus/api/v1/query"
API_PYTHON = TEAM.parent / ".venv-api" / "bin" / "python"


def title(text: str) -> None:
    print(f"\n### {text}\n", flush=True)


def post(raw: bytes) -> tuple[int, str]:
    req = urllib.request.Request(f"{API}/ingest/batch", data=raw, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode()


def metric(name: str) -> dict[str, float]:
    text = urllib.request.urlopen(f"{API}/metrics", timeout=5).read().decode()
    return {line.rsplit(" ", 1)[0]: float(line.rsplit(" ", 1)[1])
            for line in text.splitlines() if line.startswith(name)}


def prom(query: str) -> str:
    url = PROM + "?" + urllib.parse.urlencode({"query": query})
    data = json.loads(urllib.request.urlopen(url, timeout=10).read())["data"]["result"]
    if not data:
        return "pas de mesure"
    return " ; ".join(
        (",".join(f"{k}={v}" for k, v in r["metric"].items() if k not in ("instance", "job", "__name__")) or "")
        + ("=" if len(r["metric"]) > 2 else "") + f"{float(r['value'][1]):.4g}" for r in data)


def valid_batch() -> None:
    title("1. Lot valide du générateur")
    with tempfile.TemporaryDirectory() as tmp:
        lot = Path(tmp) / "lot.json"
        seed = random.randrange(1, 2**31)
        cmd = [sys.executable, str(GENERATOR), "generate", "--count", "25", "--seed", str(seed), "--output", str(lot)]
        print("$ hk2026_generator.py generate --count 25 --seed", seed, "--output lot.json")
        subprocess.run(cmd, check=True, capture_output=True)
        print("$ curl -sS -X POST localhost:19443/ingest/batch -H 'Content-Type: application/json' --data-binary @lot.json")
        code, body = post(lot.read_bytes())
        print(f"HTTP {code}\n{body}")


def corpus() -> None:
    title("2a. sample-corpus sur l'API, horloge réelle (les fixtures sont datées du 15/01/2026)")
    manifest = {c["file"]: c for c in json.loads((CORPUS / "manifest.json").read_text())["cases"]}
    for path in sorted(CORPUS.glob("0*.json")):
        code, body = post(path.read_bytes())
        expected = manifest[path.name].get("expected_http", manifest[path.name]["expected"])
        print(f"{path.name:34} attendu {str(expected):24} obtenu {code} {json.loads(body).get('cause', '')}")

    title("2b. sample-corpus à la date des fixtures, par la fonction pure process_batch (contrôles 1 à 6)")
    code = r"""
import json, sys
from datetime import datetime
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from app import ingest
FP = "d1c90cffe462bc92086e78e181b40a7f3b83435ce1d95ac2df8ce6ba4149adba"
corpus = Path(sys.argv[2])
for path in sorted(corpus.glob("0*.json")):
    raw = path.read_bytes()
    now = datetime.fromisoformat(json.loads(raw)["created_at"].replace("Z", "+00:00"))
    out = ingest.process_batch(raw, 0, FP, now=now)
    verdict = "contrôles 1 à 6 passés" if out.code == 0 else f"{out.code} {out.cause}"
    print(f"{path.name:34} {verdict:24} batch_id {out.batch_id}")
"""
    subprocess.run([str(API_PYTHON), "-c", code, str(TEAM / "api"), str(CORPUS)], check=True)
    print("05 et 06 portent le même batch_id : 06 est refusé en 409 par la contrainte UNIQUE de custody "
          "(contrôle 7, en base), démontré en 3 avec des lots régénérés.")


def controles() -> None:
    title("3. scripts/v1_controles.py --etape 7")
    subprocess.run([sys.executable, str(TEAM / "scripts" / "v1_controles.py"), "--etape", "7"], check=True)


def pow_trace() -> None:
    title("4. Difficulté sous charge : 2 x 12 000 év/s pendant 10 s, trace de /metrics toutes les 0,25 s")
    trace: list[tuple[float, float, float]] = []
    stop = threading.Event()

    def sample() -> None:
        while not stop.is_set():
            m = metric("hk_pow_")
            trace.append((time.monotonic(), m.get("hk_pow_window_events", -1), m.get("hk_pow_difficulty", -1)))
            time.sleep(0.25)

    thread = threading.Thread(target=sample, daemon=True)
    thread.start()
    time.sleep(1)
    seeds = [str(random.randrange(1, 2**31)) for _ in range(2)]
    load = subprocess.run([sys.executable, str(TEAM / "scripts" / "mesure_charge.py"), "--rate", "12000",
                           "--instances", "2", "--duration", "10", "--seeds", *seeds, "--cpus", "3"],
                          capture_output=True, text=True)
    print("\n".join(line for line in load.stdout.splitlines()[:7]))
    time.sleep(4)
    stop.set()
    thread.join()
    t0 = trace[0][0]
    first_over = next((t for t, w, _ in trace if w > 20000), None)
    first_eight = next((t for t, _, d in trace if d == 8), None)
    last_eight = max((t for t, _, d in trace if d == 8), default=None)
    back_six = next((t for t, _, d in trace if last_eight and t > last_eight and d == 6), None)
    print(f"\n{len(trace)} relevés. Fenêtre maximale : {max(w for _, w, _ in trace):.0f} événements.")
    if first_over is not None and first_eight is not None:
        print(f"fenêtre > 20 000 pour la première fois à t={first_over - t0:.2f} s ; difficulté 8 à t={first_eight - t0:.2f} s"
              f" (écart {max(0.0, first_eight - first_over):.2f} s)")
    if back_six is not None:
        print(f"dernier relevé à 8 : t={last_eight - t0:.2f} s ; retour à 6 : t={back_six - t0:.2f} s")
    print("extrait (t, fenêtre, difficulté) autour des transitions :")
    marks = {first_over, first_eight, last_eight, back_six}
    for i, (t, w, d) in enumerate(trace):
        if any(m is not None and abs(t - m) < 0.6 for m in marks):
            print(f"  t={t - t0:6.2f} s  fenêtre={w:7.0f}  difficulté={d:.0f}")


PANELS = {
    "A": [
        ("Événements reçus par seconde", "sum(rate(hk_logs_received_total[30s]))"),
        ("Événements enregistrés par seconde", "sum(rate(hk_logs_accepted_total[30s]))"),
        ("Temps d'enregistrement (99 %)", "histogram_quantile(0.99, sum by (le) (rate(hk_ingestion_seconds_bucket[1m])))"),
        ("Événements reçus mais non enregistrés", "sum(increase(hk_logs_received_total[15m])) - sum(increase(hk_logs_accepted_total[15m]))"),
        ("Erreurs du serveur (5xx)", 'sum(increase(hk_http_requests_total{code=~"5.."}[15m]))'),
        ("CPU utilisé (sur 4 vCPU)", 'sum(rate(container_cpu_usage_seconds_total{container_label_com_docker_compose_project=~"hk2026-.+",service!=""}[30s]))'),
    ],
    "B": [
        ("L'API reste debout", 'min_over_time(probe_success{job="probes",service="api"}[15m])'),
        ("Bons événements encore enregistrés (/s)", "sum(rate(hk_logs_accepted_total[30s]))"),
        ("Lots refusés faute de calcul anti-abus", 'sum(increase(hk_rejections_total{cause="pow"}[15m]))'),
        ("Temps d'enregistrement des bons lots (99 %)", "histogram_quantile(0.99, sum by (le) (rate(hk_ingestion_seconds_bucket[1m])))"),
        ("Difficulté exigée (bits)", "hk_pow_difficulty"),
        ("Redémarrages de conteneurs", 'sum(changes(container_start_time_seconds{container_label_com_docker_compose_project=~"hk2026-.+",service!=""}[15m]))'),
    ],
    "D": [
        ("Lots modifiés refusés", 'sum(increase(hk_rejections_total{cause="hash"}[15m]))'),
        ("Fausses signatures ou clés refusées", 'sum(increase(hk_rejections_total{cause=~"key|signature"}[15m]))'),
        ("Rejeux refusés", 'sum(increase(hk_rejections_total{cause="replay"}[15m]))'),
        ("Horloges décalées refusées", 'sum(increase(hk_rejections_total{cause="clock"}[15m]))'),
        ("Maillons sans signature valide (base)", "hk_db_custody_unsigned_links"),
        ("Refus déclarés = refus enregistrés ?", "abs(sum(hk_rejections_total) - hk_db_rows_rejections)"),
    ],
}


def metrics_and_panels() -> None:
    title("5a. Métriques de la partie (augmentation sur 15 min, Prometheus)")
    for query in ["sum(increase(hk_logs_received_total[15m]))", "sum(increase(hk_logs_accepted_total[15m]))",
                  "sum by (result) (increase(hk_batches_total[15m]))", "sum(increase(hk_ingestion_seconds_count[15m]))",
                  "sum by (result) (increase(hk_pow_validations_total[15m]))", "max_over_time(hk_pow_difficulty[15m])",
                  "sum by (cause) (increase(hk_rejections_total[15m]))", "max_over_time(hk_pow_window_events[15m])"]:
        print(f"{query:62} {prom(query)}")
    title("5b. Cases « lecture simple » des tableaux A, B et D, mêmes requêtes que Grafana ($__range = 15m)")
    for board, panels in PANELS.items():
        for name, query in panels:
            print(f"{board}  {name:46} {prom(query)}")


def main() -> int:
    print("début :", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    valid_batch()
    corpus()
    controles()
    pow_trace()
    time.sleep(20)          # Prometheus relève toutes les 2 s, l'exportateur base toutes les 5 s
    metrics_and_panels()
    print("\nfin :", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
