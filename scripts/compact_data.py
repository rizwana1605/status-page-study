"""Gzip finished days. Today's files (UTC) stay as plain text because collection still appends to them.

    python3 -m scripts.compact_data --data-dir data-branch
"""
from __future__ import annotations

import argparse
import gzip
import os
import shutil
import sys
from pathlib import Path

from collectors.common import day_of, now

KINDS = ("probe", "status", "crowd", "runs")


def compact(root, today: str) -> list[str]:
    done = []
    for kind in KINDS:
        folder = Path(root) / kind
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.jsonl")):
            if path.name[:10] >= today:
                continue
            target = path.with_name(path.name + ".gz")
            tmp = target.with_suffix(".gz.tmp")
            with open(path, "rb") as src, gzip.open(tmp, "wb", compresslevel=9) as dst:
                shutil.copyfileobj(src, dst)
            os.replace(tmp, target)
            path.unlink()
            done.append(str(target))
    return done


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--today", default=None, help="override today's UTC date (YYYY-MM-DD), for tests")
    args = ap.parse_args(argv)
    done = compact(args.data_dir, args.today or day_of(now()))
    print(f"compacted {len(done)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
