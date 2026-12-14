"""Mesure de charge reproductible : générateur(s) bridé(s) en CPU, CPU de l'API affiché.

Usage, depuis le dossier d'équipe :
    python scripts/mesure_charge.py --rate 12000 --instances 2 --duration 10 --seeds 303 404 --cpus 3

- chaque instance du générateur `load` tourne sous `taskset -c <cpus>` : elle ne prend pas
  le CPU de l'API (la machine n'a que 4 cœurs) ;
- le CPU de l'API est lu dans son cgroup (cpu.stat, usage_usec) toutes les 0,5 s ;
- la latence serveur vient de la DIFFÉRENCE de l'histogramme hk_ingestion_seconds avant/après ;
- les lignes « verrou_custody » écrites par l'API pendant la mesure sont recopiées.
Les seeds doivent changer d'une mesure à l'autre : le générateur dérive les batch_id de la seed,
et un batch_id déjà accepté serait refusé en 409.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

TEAM = Path(__file__).resolve().parents[1]
GENERATOR = TEAM.parent / "Phase 1 HK_2026" / "KIT" / "generator-dev" / "hk2026_generator.py"
TOOLS_PYTHON = TEAM.parent / ".venv-tools" / "bin" / "python"


def api_cgroup() -> Path:
    cid = subprocess.run(["docker", "compose", "ps", "-q", "api"], cwd=TEAM, capture_output=True,
                         text=True, check=True).stdout.strip()
    full = subprocess.run(["docker", "inspect", "-f", "{{.Id}}", cid], capture_output=True, text=True,
                          check=True).stdout.strip()
    path = Path(f"/sys/fs/cgroup/system.slice/docker-{full}.scope")
    if not path.is_dir():
        sys.exit(f"cgroup de l'API introuvable : {path}")
    return path


def cpu_usage_s(cgroup: Path) -> float:
    for line in (cgroup / "cpu.stat").read_text().splitlines():
        if line.startswith("usage_usec "):
            return int(line.split()[1]) / 1e6
    raise RuntimeError("usage_usec absent")


def histogram(url: str) -> dict[float, float]:
    text = urllib.request.urlopen(url, timeout=5).read().decode()
    buckets = {}
    for m in re.finditer(r'^hk_ingestion_seconds_bucket\{le="([^"]+)"\} (\S+)$', text, re.M):
        buckets[float("inf") if m.group(1) == "+Inf" else float(m.group(1))] = float(m.group(2))
    return buckets


def quantile(delta: dict[float, float], q: float) -> float | None:
    """Quantile par interpolation linéaire dans les seaux (méthode histogram_quantile)."""
    bounds = sorted(delta)
    total = delta[bounds[-1]]
    if total <= 0:
        return None
    rank, previous_bound, previous_count = q * total, 0.0, 0.0
    for bound in bounds:
        if delta[bound] >= rank:
            if bound == float("inf"):
                return previous_bound
            span = delta[bound] - previous_count
            return previous_bound + (bound - previous_bound) * ((rank - previous_count) / span if span else 1)
        previous_bound, previous_count = bound, delta[bound]
    return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://localhost:19443")
    parser.add_argument("--rate", type=int, default=12000, help="événements/s par instance")
    parser.add_argument("--instances", type=int, default=2)
    parser.add_argument("--duration", type=float, default=10)
    parser.add_argument("--seeds", type=int, nargs="+", required=True)
    parser.add_argument("--cpus", default="3", help="CPU autorisés au générateur (taskset -c)")
    parser.add_argument("--difficulty", type=int, default=8)
    args = parser.parse_args()
    if len(args.seeds) != args.instances:
        sys.exit("une seed par instance")

    cgroup = api_cgroup()
    metrics_url = f"{args.base_url}/metrics"
    started_iso = datetime.now(timezone.utc).isoformat()
    hist_before = histogram(metrics_url)
    samples: list[tuple[float, float]] = []
    stop = threading.Event()

    def sampler() -> None:
        while not stop.is_set():
            samples.append((time.monotonic(), cpu_usage_s(cgroup)))
            time.sleep(0.5)

    thread = threading.Thread(target=sampler, daemon=True)
    thread.start()
    time.sleep(1.0)
    reports = []
    with tempfile.TemporaryDirectory() as tmp:
        procs = []
        for i, seed in enumerate(args.seeds):
            report = Path(tmp) / f"r{i}.json"
            cmd = ["taskset", "-c", args.cpus, str(TOOLS_PYTHON), str(GENERATOR), "load",
                   "--url", f"{args.base_url}/ingest/batch", "--rate", str(args.rate),
                   "--duration", str(args.duration), "--seed", str(seed),
                   "--difficulty", str(args.difficulty), "--report", str(report)]
            procs.append((subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE), report))
        for proc, report in procs:
            _, err = proc.communicate()
            if proc.returncode != 0:
                print(err.decode()[-500:])
            reports.append(json.loads(report.read_text()))
    time.sleep(1.0)
    stop.set()
    thread.join()
    hist_after = histogram(metrics_url)

    rates = [(b[1] - a[1]) / (b[0] - a[0]) * 100 for a, b in zip(samples, samples[1:]) if b[0] > a[0]]
    busy = [r for r in rates if r > 5]
    delta = {k: hist_after[k] - hist_before.get(k, 0) for k in hist_after}
    statuses: dict[str, int] = {}
    for r in reports:
        for code, n in r["status_counts"].items():
            statuses[code] = statuses.get(code, 0) + n

    print(f"générateur : {args.instances} x {args.rate} év/s visés, {args.duration} s, difficulté {args.difficulty},"
          f" taskset -c {args.cpus}")
    for i, r in enumerate(reports):
        lat = r["client_latency_ms"]
        print(f"  instance {i} : {r['achieved_events_per_second']:.0f} év/s atteints, {r['batches_sent']} lots,"
              f" codes {r['status_counts']}, latence client p50={lat['p50']:.0f} p95={lat['p95']:.0f} p99={lat['p99']:.0f} ms")
    print(f"  total atteint : {sum(r['achieved_events_per_second'] for r in reports):.0f} év/s ; codes {statuses}")
    count = delta[float("inf")]
    p50, p99 = quantile(delta, 0.5), quantile(delta, 0.99)
    print(f"serveur hk_ingestion_seconds : {count:.0f} lots, p50≈{p50 * 1000:.0f} ms, p99≈{p99 * 1000:.0f} ms"
          if count else "serveur : aucun lot accepté")
    if busy:
        print(f"CPU de l'API (quota 150 %) : moyenne {sum(busy) / len(busy):.0f} %, max {max(busy):.0f} %"
              f" sur {len(busy)} échantillons de 0,5 s en charge")
    batches = sum(r["batches_sent"] for r in reports)
    if batches and len(samples) > 1:
        used_ms = (samples[-1][1] - samples[0][1]) * 1000
        span = samples[-1][0] - samples[0][0]
        print(f"CPU de l'API par lot : {used_ms:.0f} ms sur {span:.1f} s pour {batches} lots"
              f" = {used_ms / batches:.1f} ms/lot (brut : repos, sondes et /metrics compris)")
    logs = subprocess.run(["docker", "compose", "logs", "api", "--since", started_iso, "--no-log-prefix"],
                          cwd=TEAM, capture_output=True, text=True).stdout
    lock_lines = [line for line in logs.splitlines() if line.startswith("verrou_custody")]
    for line in lock_lines:
        print("  " + line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
