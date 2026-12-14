"""Continuous-operation test (scope 15: "at least 24 hours ... report CPU, RAM,
successful/failed/skipped jobs and remaining defects").

Run it next to a running collector (collection resumed):

    .venv\\Scripts\\python scripts\\soak_test.py --hours 24

Every --interval seconds it records the collector's CPU and memory (its own process and
the browser), the allowance and job counts to logs\\soak_<start>.csv. At the end (or on
Ctrl+C) it writes docs\\test_evidence\\soak_report_<start>.md with the summary:
duration, CPU/RAM average and peak, memory growth per hour (leak check), jobs by state,
failures with their reasons, warnings/errors logged, and the allowance used.
It only reads from the collector; it never starts downloads.
"""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import statistics
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def status(url: str) -> dict | None:
    try:
        with urllib.request.urlopen(url + "/api/status", timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=float, default=24.0)
    ap.add_argument("--interval", type=int, default=60, help="seconds between samples")
    ap.add_argument("--url", default="http://127.0.0.1:8765")
    ap.add_argument("--db", default=str(ROOT / "data" / "collector.db"))
    a = ap.parse_args()

    start = datetime.now(timezone.utc)
    tag = datetime.now().strftime("%Y%m%d_%H%M")
    (ROOT / "logs").mkdir(exist_ok=True)
    csv_path = ROOT / "logs" / f"soak_{tag}.csv"
    fields = ["time", "status", "collector_cpu_percent", "collector_memory_mb", "processes", "system_cpu_percent",
              "system_memory_percent", "quota_used", "quota_remaining", "pending", "current_job"]
    samples, offline = [], 0
    end = time.monotonic() + a.hours * 3600
    print(f"Soak test for {a.hours} h, sampling every {a.interval} s -> {csv_path}  (Ctrl+C to stop early)")
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        try:
            while time.monotonic() < end:
                s = status(a.url)
                row = {"time": datetime.now().isoformat(timespec="seconds")}
                if s is None:
                    offline += 1
                    row["status"] = "offline"
                else:
                    r = s.get("resources") or {}
                    row.update({k: r.get(k) for k in fields if k in r})
                    row.update({"status": s["status"], "quota_used": s["quota"]["used"],
                                "quota_remaining": s["quota"]["remaining"], "pending": s["pending"],
                                "current_job": (s.get("current_job") or {}).get("label")})
                    samples.append(row)
                w.writerow(row)
                f.flush()
                time.sleep(a.interval)
        except KeyboardInterrupt:
            print("stopped early")
    report = write_report(start, samples, offline, a, csv_path, tag)
    print(f"Report: {report}")
    return 0


def write_report(start, samples, offline, a, csv_path, tag) -> Path:
    stop = datetime.now(timezone.utc)
    hours = (stop - start).total_seconds() / 3600
    con = sqlite3.connect(a.db)
    con.row_factory = sqlite3.Row
    since = start.isoformat(timespec="seconds")
    states = {r["state"]: r["n"] for r in con.execute(
        "SELECT state, COUNT(*) n FROM jobs WHERE updated_at>=? GROUP BY state", (since,))}
    failures = con.execute(
        "SELECT report_id, view, state, COALESCE(last_error, reason) why, updated_at FROM jobs "
        "WHERE updated_at>=? AND state IN ('FAILED','QUARANTINED') ORDER BY updated_at", (since,)).fetchall()
    skipped = con.execute("SELECT reason, COUNT(*) n FROM jobs WHERE updated_at>=? AND state='SKIPPED' "
                          "GROUP BY reason ORDER BY n DESC", (since,)).fetchall()
    events = con.execute("SELECT level, COUNT(*) n FROM events WHERE time>=? AND level IN ('warning','error','attention') "
                         "GROUP BY level", (since,)).fetchall()
    last_errors = con.execute("SELECT time, component, message FROM events WHERE time>=? AND level IN ('error','attention') "
                              "ORDER BY id DESC LIMIT 15", (since,)).fetchall()
    files = con.execute("SELECT COUNT(*) n FROM catalog WHERE downloaded_at>=?", (since,)).fetchone()["n"]

    def num(k):
        return [float(s[k]) for s in samples if s.get(k) not in (None, "")]
    cpu, mem, sys_cpu = num("collector_cpu_percent"), num("collector_memory_mb"), num("system_cpu_percent")
    growth = None
    if len(mem) >= 10 and hours > 0.2:
        first = statistics.mean(mem[: max(3, len(mem) // 10)])
        last = statistics.mean(mem[-max(3, len(mem) // 10):])
        growth = (last - first) / hours
    out_dir = ROOT / "docs" / "test_evidence"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"soak_report_{tag}.md"
    lines = [f"# Continuous-operation test {tag}", "",
             f"* Period: {start.astimezone():%Y-%m-%d %H:%M} to {stop.astimezone():%Y-%m-%d %H:%M} ({hours:.1f} h; target {a.hours} h)",
             f"* Samples: {len(samples)} (every {a.interval} s); collector unreachable in {offline} sample(s)",
             f"* Raw data: `{csv_path.name}` in the logs folder", "", "## Resources", "",
             "| | average | peak |", "|---|---|---|"]
    if cpu:
        lines.append(f"| Collector CPU (% of machine) | {statistics.mean(cpu):.1f} | {max(cpu):.1f} |")
    if mem:
        lines.append(f"| Collector + browser memory (MB) | {statistics.mean(mem):.0f} | {max(mem):.0f} |")
    if sys_cpu:
        lines.append(f"| Whole machine CPU (%) | {statistics.mean(sys_cpu):.1f} | {max(sys_cpu):.1f} |")
    if growth is not None:
        verdict = "no sign of a leak" if growth < 20 else "check for a leak"
        lines += ["", f"Memory trend: {growth:+.1f} MB per hour ({verdict}; the browser is also restarted every "
                      f"`browser.restart_after_jobs` jobs)."]
    lines += ["", "## Jobs", "", "| state | jobs |", "|---|---|"] + [f"| {k} | {v} |" for k, v in sorted(states.items())]
    lines += ["", f"Files published: {files}"]
    if samples:
        lines += [f"Allowance at the end: {samples[-1].get('quota_used')} used, {samples[-1].get('quota_remaining')} remaining"]
    if skipped:
        lines += ["", "### Skipped (reason: count)", ""] + [f"* {r['reason']}: {r['n']}" for r in skipped]
    if failures:
        lines += ["", "### Failed or quarantined", ""] + [f"* {r['updated_at'][:16]} {r['report_id']}/{r['view']} "
                                                       f"{r['state']}: {(r['why'] or '')[:160]}" for r in failures]
    lines += ["", "## Warnings and errors logged", ""] + ([f"* {r['level']}: {r['n']}" for r in events] or ["* none"])
    if last_errors:
        lines += ["", "Most recent:", ""] + [f"* {r['time'][:16]} [{r['component']}] {r['message'][:160]}" for r in last_errors]
    lines += ["", "## Remaining defects", "", "_Fill in after reviewing the failures above._", ""]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


if __name__ == "__main__":
    sys.exit(main())
