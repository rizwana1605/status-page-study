"""Run one collection round: probes, status pages, and (every 15 minutes) crowd signals.

    python3 -m collectors.run_all --data-dir data-branch

Exit codes: 0 ok, 1 nothing worked at all (probable runner or network problem), 2 bad config.
With --idle-ok a config problem exits 0 with a warning instead, so a repository that is not set up
yet does not send a failure email every 5 minutes.
"""
from __future__ import annotations

import argparse
import os
import sys
from concurrent.futures import ThreadPoolExecutor

from . import crowd, probe, status
from .common import ConfigError, Store, iso, load_config, now, select_providers

CROWD_EVERY_N_RUNS = 3  # with a 5-minute schedule this polls crowd signals every 15 minutes


def crowd_due(ts: float, mode: str) -> bool:
    if mode == "always":
        return True
    if mode == "never":
        return False
    return int(ts // 300) % CROWD_EVERY_N_RUNS == 0


def run(providers: list[dict], store: Store, *, contact: str, crowd_mode: str = "auto",
        probe_timeout: float = 10.0, status_timeout: float = 20.0, ts: float | None = None) -> dict:
    t0 = ts if ts is not None else now()

    # 1. Probes first, so their timing is not disturbed by the other collectors.
    probes = probe.probe_all(providers, contact=contact, timeout=probe_timeout)
    store.append("probe", t0, probes)

    # 2. Status pages.
    state = store.load_state("status")
    status_records, status_errors, status_ok = [], [], 0

    def poll(p):
        try:
            return p["key"], status.poll_status(p, state.get(p["key"]), t0, contact=contact, timeout=status_timeout), None
        except Exception as exc:  # noqa: BLE001 - one broken feed must not stop the others
            return p["key"], None, f"{type(exc).__name__}: {exc}"[:160]

    with ThreadPoolExecutor(max_workers=8) as pool:
        for key, result, err in pool.map(poll, providers):
            if err:
                status_errors.append({"p": key, "e": err})
                continue
            records, new_state = result
            state[key] = new_state
            status_records.extend(records)
            status_ok += 1
    store.append("status", t0, status_records)
    store.save_state("status", state)

    # 3. Crowd signals, on a slower cadence.
    crowd_ran, crowd_records, crowd_errors = crowd_due(t0, crowd_mode), [], 0
    if crowd_ran:
        cstate = store.load_state("crowd")

        def poll_c(p):
            try:
                return p["key"], crowd.poll_crowd(p, cstate.get(p["key"]), t0, contact=contact), None
            except Exception as exc:  # noqa: BLE001
                return p["key"], None, str(exc)[:160]

        with ThreadPoolExecutor(max_workers=4) as pool:
            for key, result, err in pool.map(poll_c, providers):
                if err:
                    crowd_errors += 1
                    continue
                records, new_state = result
                cstate[key] = new_state
                crowd_records.extend(records)
        store.append("crowd", t0, crowd_records)
        store.save_state("crowd", cstate)

    t1 = now()
    summary = {
        "t0": round(t0, 3),
        "t1": round(t1, 3),
        "gh_run": os.environ.get("GITHUB_RUN_ID"),
        "gh_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
        "n_providers": len(providers),
        "probes": len(probes),
        "probe_bad": sum(probe.is_bad(r) for r in probes),
        "status_ok": status_ok,
        "status_err": len(status_errors),
        "status_errors": status_errors,
        "status_new": len(status_records),
        "crowd": "ran" if crowd_ran else "skipped",
        "crowd_err": crowd_errors,
        "crowd_new": len(crowd_records),
    }
    store.append("runs", t0, [summary])
    return summary


def _not_ready(message: str, idle_ok: bool) -> int:
    if idle_ok:
        print(f"::warning::nothing collected, not set up yet: {message}")
        return 0
    print(f"config error: {message}", file=sys.stderr)
    return 2


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", required=True, help="folder that receives probe/, status/, crowd/, runs/, state/")
    ap.add_argument("--config", default=None, help="provider file (default: providers.json)")
    ap.add_argument("--crowd", choices=["auto", "always", "never"], default="auto")
    ap.add_argument("--include-unverified", action="store_true", help="also collect providers not yet verified")
    ap.add_argument("--only", default="", help="comma-separated provider keys")
    ap.add_argument("--idle-ok", action="store_true", help="exit 0 (with a warning) when not set up yet")
    args = ap.parse_args(argv)

    try:
        cfg = load_config(args.config)
        providers = select_providers(
            cfg, include_unverified=args.include_unverified,
            only=[k for k in args.only.split(",") if k])
    except ConfigError as exc:
        return _not_ready(str(exc), args.idle_ok)
    if not providers:
        return _not_ready("no providers selected. Run the 'verify' workflow first, "
                          "or pass --include-unverified.", args.idle_ok)

    s = run(providers, Store(args.data_dir), contact=cfg["contact"], crowd_mode=args.crowd)
    print(f"{iso(s['t0'])} providers={s['n_providers']} probes={s['probes']} bad={s['probe_bad']} "
          f"status_ok={s['status_ok']} status_err={s['status_err']} new_status={s['status_new']} "
          f"crowd={s['crowd']} new_crowd={s['crowd_new']} took={s['t1'] - s['t0']:.1f}s")
    for err in s["status_errors"]:
        print(f"  status error {err['p']}: {err['e']}")
    if s["probes"] and s["probe_bad"] == s["probes"] and s["status_ok"] == 0:
        print("every probe and every status fetch failed: runner or network problem", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
