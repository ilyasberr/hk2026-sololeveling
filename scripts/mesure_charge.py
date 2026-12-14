"""Mesure de charge reproductible : générateur(s) bridé(s) en CPU, CPU de l'API affiché.

Usage, depuis le dossier d'équipe :
    python scripts/mesure_charge.py --rate 12000 --instances 2 --duration 10 --seeds 303 404 --cpus 3

- chaque instance du générateur `load` tourne sous `taskset -c <cpus>` : elle ne prend pas
  le CPU de l'API (la machine n'a que 4 cœurs) ;
- le CPU de l'API est lu dans son cgroup (cpu.stat, usage_usec) toutes les 0,5 s ;
- la latence serveur vient de la DIFFÉRENCE de l'histogramme hk_ingestion_seconds avant/après ;
- les lignes « verrou_custody » écrites par l'API pendant la mesure sont recopiées ;
- cpu.stat de l'API et de la base (`hot`) : périodes bridées par le quota (nr_throttled,
  throttled_usec), au total et par tranche de 0,5 s, pour expliquer un pic de latence ;
- CPU de toute la machine (/proc/stat) : distingue notre bridage d'une contention de l'hôte ;
- une ligne JSON par exécution est ajoutée à docs/mesures/charge.jsonl (--journal), pour garder
  les p50/p99 de chaque passage, y compris les mauvais.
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


JOURNAL = TEAM / "docs" / "mesures" / "charge.jsonl"


def service_cgroup(service: str) -> Path:
    cid = subprocess.run(["docker", "compose", "ps", "-q", service], cwd=TEAM, capture_output=True,
                         text=True, check=True).stdout.strip()
    full = subprocess.run(["docker", "inspect", "-f", "{{.Id}}", cid], capture_output=True, text=True,
                          check=True).stdout.strip()
    path = Path(f"/sys/fs/cgroup/system.slice/docker-{full}.scope")
    if not path.is_dir():
        sys.exit(f"cgroup du service {service} introuvable : {path}")
    return path


def api_cgroup() -> Path:
    return service_cgroup("api")


def cpu_stat(cgroup: Path) -> dict[str, int]:
    return {k: int(v) for k, v in (line.split() for line in (cgroup / "cpu.stat").read_text().splitlines())}


def host_cpu() -> tuple[int, int]:
    """(jiffies actifs, jiffies totaux) de toute la machine."""
    fields = [int(x) for x in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]]
    idle = fields[3] + fields[4]                       # idle + iowait
    return sum(fields) - idle, sum(fields)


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
    parser.add_argument("--label", default="", help="étiquette libre du passage (ex. V2)")
    parser.add_argument("--journal", type=Path, default=JOURNAL, help="fichier JSONL ; '-' pour ne rien écrire")
    args = parser.parse_args()
    if len(args.seeds) != args.instances:
        sys.exit("une seed par instance")

    cgroup = api_cgroup()
    hot_cgroup = service_cgroup("hot")
    metrics_url = f"{args.base_url}/metrics"
    started_iso = datetime.now(timezone.utc).isoformat()
    hist_before = histogram(metrics_url)
    samples: list[tuple[float, float]] = []
    stats: list[tuple[float, dict[str, int], dict[str, int], tuple[int, int]]] = []
    stop = threading.Event()

    def sampler() -> None:
        while not stop.is_set():
            now = time.monotonic()
            samples.append((now, cpu_usage_s(cgroup)))
            stats.append((now, cpu_stat(cgroup), cpu_stat(hot_cgroup), host_cpu()))
            time.sleep(0.5)

    thread = threading.Thread(target=sampler, daemon=True)
    thread.start()
    time.sleep(1.0)
    load_t0 = time.monotonic()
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
    throttling = {}
    for index, service in ((1, "api"), (2, "hot")):
        first, last = stats[0][index], stats[-1][index]
        periods = last["nr_periods"] - first["nr_periods"]
        throttled = last["nr_throttled"] - first["nr_throttled"]
        throttled_ms = (last["throttled_usec"] - first["throttled_usec"]) / 1000
        throttling[service] = {"periods": periods, "throttled": throttled, "throttled_ms": round(throttled_ms, 1)}
        share = f"{throttled / periods * 100:.0f} %" if periods else "-"
        print(f"bridage CPU {service:3} (cpu.stat) : {throttled} périodes bridées sur {periods} ({share}),"
              f" {throttled_ms:.0f} ms de bridage cumulé")
    worst = []
    for (t_a, api_a, _, host_a), (t_b, api_b, _, host_b) in zip(stats, stats[1:]):
        ms = (api_b["throttled_usec"] - api_a["throttled_usec"]) / 1000
        busy = (host_b[0] - host_a[0]) / max(1, host_b[1] - host_a[1]) * 100
        worst.append((ms, t_a - load_t0, busy))
    worst.sort(reverse=True)
    if worst and worst[0][0] > 0:
        print("  tranches de 0,5 s les plus bridées (API) : " + " ; ".join(
            f"t={t:+.1f} s {ms:.0f} ms (machine {busy:.0f} %)" for ms, t, busy in worst[:3] if ms > 0))
    host_busy = (stats[-1][3][0] - stats[0][3][0]) / max(1, stats[-1][3][1] - stats[0][3][1]) * 100
    host_peak = max((b for _, _, b in worst), default=0.0)
    load_avg = Path("/proc/loadavg").read_text().split()[:3]
    print(f"machine (4 cœurs) : CPU moyen {host_busy:.0f} %, max {host_peak:.0f} % par 0,5 s ; charge {' '.join(load_avg)}")

    if str(args.journal) != "-":
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=TEAM, capture_output=True,
                                text=True).stdout.strip()
        dirty = bool(subprocess.run(["git", "status", "--porcelain", "--", "api"], cwd=TEAM,
                                    capture_output=True, text=True).stdout.strip())
        entry = {
            "at": started_iso, "label": args.label, "commit": commit + ("+modifié" if dirty else ""),
            "rate_per_instance": args.rate, "instances": args.instances, "duration_s": args.duration,
            "seeds": args.seeds, "difficulty": args.difficulty,
            "achieved_events_per_s": round(sum(r["achieved_events_per_second"] for r in reports)),
            "codes": statuses,
            "server_p50_ms": round(p50 * 1000, 1) if count and p50 is not None else None,
            "server_p99_ms": round(p99 * 1000, 1) if count and p99 is not None else None,
            "client_p99_ms": [round(r["client_latency_ms"]["p99"]) for r in reports],
            "api_cpu_ms_per_batch": round(used_ms / batches, 1) if batches and len(samples) > 1 else None,
            "throttling": throttling, "host_cpu_mean_pct": round(host_busy), "host_cpu_peak_pct": round(host_peak),
            "loadavg": load_avg,
        }
        args.journal.parent.mkdir(parents=True, exist_ok=True)
        with args.journal.open("a", encoding="utf-8") as journal:
            journal.write(json.dumps(entry, ensure_ascii=False) + "\n")
        print(f"journal : une ligne ajoutée à {args.journal.relative_to(TEAM) if args.journal.is_relative_to(TEAM) else args.journal}")
    logs = subprocess.run(["docker", "compose", "logs", "api", "--since", started_iso, "--no-log-prefix"],
                          cwd=TEAM, capture_output=True, text=True).stdout
    lock_lines = [line for line in logs.splitlines() if line.startswith("verrou_custody")]
    for line in lock_lines:
        print("  " + line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
