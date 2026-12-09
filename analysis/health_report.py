"""Data health report: did collection keep running, and is each provider being measured?

    python3 -m analysis.health_report --data-dir data-branch --days 2 --out data-branch/reports/health.md

Prints Markdown. With --fail-if-missing-over 0.10 it exits with code 3 when the last full UTC day
is missing more than 10% of the expected runs (used by the daily workflow to open an issue).
"""
from __future__ import annotations

import argparse
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from collectors.common import day_of, now, read_jsonl

EXPECTED_RUNS_PER_DAY = 288  # one run every 5 minutes


def _days_back(today: str, n: int) -> list[str]:
    d = datetime.strptime(today, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return [(d - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(n, -1, -1)]


def _dir_size_mb(root: Path) -> float:
    total = sum(p.stat().st_size for p in root.rglob("*") if p.is_file() and ".git" not in p.parts)
    return total / 1_000_000


def first_data_day(root) -> str | None:
    folder = Path(root) / "runs"
    names = sorted(p.name[:10] for p in folder.glob("*.jsonl*")) if folder.is_dir() else []
    return names[0] if names else None


def build_report(root, *, days: int = 2, expected: int = EXPECTED_RUNS_PER_DAY, ts: float | None = None) -> tuple[str, float | None]:
    """Return (markdown, missing fraction of the last full day or None if it is not judged)."""
    ts = ts if ts is not None else now()
    today = day_of(ts)
    window = _days_back(today, days)
    first, last = window[0], window[-1]

    runs_by_day: dict[str, int] = defaultdict(int)
    status_err: dict[str, int] = defaultdict(int)
    n_runs = 0
    for r in read_jsonl(root, "runs", first_day=first, last_day=last):
        runs_by_day[day_of(r["t0"])] += 1
        n_runs += 1
        for e in r.get("status_errors", []):
            status_err[e["p"]] += 1

    probes: dict[str, list[dict]] = defaultdict(list)
    for r in read_jsonl(root, "probe", first_day=first, last_day=last):
        probes[r["p"]].append(r)

    new_incidents: dict[str, int] = defaultdict(int)
    for r in read_jsonl(root, "status", first_day=first, last_day=last):
        if r.get("is_new") and not r.get("backfill"):
            new_incidents[r["p"]] += 1

    lines = [f"# Data health, window {first} to {last} (UTC)", "", "## Runs per day", "",
             "| Day | Runs | Expected | Missing |", "| --- | --- | --- | --- |"]
    for d in window:
        n = runs_by_day.get(d, 0)
        if d == today:
            lines.append(f"| {d} (today, partial) | {n} | - | - |")
        else:
            lines.append(f"| {d} | {n} | {expected} | {max(0.0, 1 - n / expected):.0%} |")

    yesterday = window[-2] if len(window) >= 2 else None
    started = first_data_day(root)
    missing = None
    if yesterday and started and started < yesterday:
        missing = max(0.0, 1 - runs_by_day.get(yesterday, 0) / expected)
        lines += ["", f"Last full day ({yesterday}) is missing {missing:.0%} of its runs."]
    elif yesterday:
        lines += ["", "Collection started less than a full day ago, so no daily gap check yet."]

    lines += ["", "## Providers", "",
              "| Provider | Probes | Success | Median ms | Feed errors | New incidents |",
              "| --- | --- | --- | --- | --- | --- |"]
    for key in sorted(set(probes) | set(status_err) | set(new_incidents)):
        rows = probes.get(key, [])
        ok = [r for r in rows if r.get("e") is None and (r.get("s") or 0) < 500]
        pct = f"{len(ok) / len(rows):.1%}" if rows else "-"
        med = f"{statistics.median(r['ms'] for r in ok):.0f}" if ok else "-"
        lines.append(f"| {key} | {len(rows)} | {pct} | {med} | {status_err.get(key, 0)} of {n_runs} runs | {new_incidents.get(key, 0)} |")

    lines += ["", f"Data size on disk: {_dir_size_mb(Path(root)):.1f} MB", ""]
    return "\n".join(lines), missing


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--days", type=int, default=2)
    ap.add_argument("--out", default=None)
    ap.add_argument("--fail-if-missing-over", type=float, default=None)
    args = ap.parse_args(argv)

    report, missing = build_report(args.data_dir, days=args.days)
    print(report)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(report, encoding="utf-8")
    if args.fail_if_missing_over is not None and missing is not None and missing > args.fail_if_missing_over:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
