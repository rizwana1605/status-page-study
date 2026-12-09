"""Check every provider in providers.json: does its status feed parse, do its probe URLs answer?

    python3 -m scripts.verify_providers --write

With --write it updates providers.json in place (verified, verify_note, verified_at, and the
probe URLs that work) and writes reports/verify_report.md. A provider is verified when its
status feed parses and at least one probe URL answers with a non-5xx status that is not a
403/429 (those usually mean the site is blocking automated clients).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from collectors import probe, status
from collectors.common import ConfigError, iso, load_config, now

ROOT = Path(__file__).resolve().parent.parent


def verify_provider(p: dict, *, contact: str, timeout: float = 20.0) -> dict:
    result = {"status_ok": False, "status_note": "", "probe_ok": [], "probe_failed": []}
    try:
        items = status.fetch_items(p, contact=contact, timeout=timeout)
        newest = max([i["event_ts"] for i in items if i["event_ts"]], default=None)
        result["status_ok"] = True
        result["status_note"] = f"{len(items)} items" + (f", newest {iso(newest)}" if newest else "")
    except Exception as exc:  # noqa: BLE001
        result["status_note"] = f"{type(exc).__name__}: {exc}"[:140]
    for url in p["probe_urls"]:
        rec = probe.probe_once(url, timeout=10.0, contact=contact)
        if rec["e"] is None and rec["s"] is not None and rec["s"] < 500 and rec["s"] not in (403, 429):
            result["probe_ok"].append(url)
        else:
            result["probe_failed"].append({"url": url, "why": rec["e"] or f"HTTP {rec['s']}"})
    return result


def apply_result(p: dict, r: dict, ts: float) -> None:
    p["verified"] = bool(r["status_ok"] and r["probe_ok"])
    p["verified_at"] = iso(ts)
    notes = [f"feed: {r['status_note']}" if r["status_ok"] else f"feed FAILED: {r['status_note']}"]
    if r["probe_failed"]:
        notes.append("probe failed: " + "; ".join(f"{f['url']} ({f['why']})" for f in r["probe_failed"]))
    p["verify_note"] = " | ".join(notes)
    if r["probe_ok"]:
        p["probe_urls_failed"] = [f["url"] for f in r["probe_failed"]]
        p["probe_urls"] = r["probe_ok"]


def render_report(providers: list[dict], ts: float) -> str:
    ok = [p for p in providers if p.get("verified")]
    lines = [f"# Provider verification, {iso(ts)}", "",
             f"{len(ok)} of {len(providers)} providers verified.", "",
             "| Provider | Category | Verified | Detail |", "| --- | --- | --- | --- |"]
    for p in providers:
        lines.append(f"| {p['name']} | {p['category']} | {'yes' if p.get('verified') else 'NO'} | "
                     f"{p.get('verify_note', '').replace('|', '/')} |")
    lines += ["", "Unverified providers are skipped by the collector. Fix the feed or probe URL in "
              "providers.json and run the verify workflow again, or drop the provider.", ""]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=None)
    ap.add_argument("--write", action="store_true", help="update providers.json and write the report")
    ap.add_argument("--report", default=str(ROOT / "reports" / "verify_report.md"))
    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    ts = now()
    for p in cfg["providers"]:
        apply_result(p, verify_provider(p, contact=cfg["contact"]), ts)
    report = render_report(cfg["providers"], ts)
    print(report)

    if args.write:
        out = {k: v for k, v in cfg.items() if not k.startswith("_")}
        out["contact"] = json.loads(Path(cfg["_path"]).read_text(encoding="utf-8")).get("contact", "REPLACE_WITH_EMAIL")
        Path(cfg["_path"]).write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(report, encoding="utf-8")
        print(f"wrote {cfg['_path']} and {args.report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
