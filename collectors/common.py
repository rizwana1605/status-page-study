"""Shared helpers for the status page study collectors.

Standard library only, so the GitHub Actions runner needs no pip install.
"""
from __future__ import annotations

import gzip
import json
import os
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Iterator

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "providers.json"
PLACEHOLDER_CONTACT = "REPLACE_WITH_EMAIL"
STATUS_TYPES = {"statuspage", "rss", "gcp"}
DISCLOSURE_POLICIES = {"all-incidents", "major-only", "unknown"}


class ConfigError(Exception):
    """The provider file or contact setting is not usable."""


# --------------------------------------------------------------------------- time
def now() -> float:
    return time.time()


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def day_of(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def parse_time(value) -> float | None:
    """ISO-8601 or RFC-2822 timestamp to epoch seconds (UTC). None if unparseable."""
    if not value or not isinstance(value, str):
        return None
    value = value.strip()
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        try:
            dt = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


# --------------------------------------------------------------------------- config
def load_config(path=None, *, require_contact: bool = True) -> dict:
    """Load and validate providers.json. The contact comes from STUDY_CONTACT or the file."""
    path = Path(path or os.environ.get("PROVIDERS_FILE") or DEFAULT_CONFIG)
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"provider file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"provider file is not valid JSON: {exc}") from exc

    contact = (os.environ.get("STUDY_CONTACT") or cfg.get("contact") or "").strip()
    if require_contact and (not contact or contact == PLACEHOLDER_CONTACT or "@" not in contact):
        raise ConfigError(
            "no contact email set. Add a repository secret named STUDY_CONTACT "
            "(or set the STUDY_CONTACT environment variable). It goes in the User-Agent "
            "so providers can reach you."
        )

    seen: set[str] = set()
    for idx, p in enumerate(cfg.get("providers", [])):
        where = f"providers[{idx}]"
        for key in ("key", "name", "category", "status", "probe_urls"):
            if key not in p:
                raise ConfigError(f"{where} is missing '{key}'")
        if p["key"] in seen:
            raise ConfigError(f"duplicate provider key: {p['key']}")
        seen.add(p["key"])
        st = p["status"]
        if st.get("type") not in STATUS_TYPES:
            raise ConfigError(f"{p['key']}: status.type must be one of {sorted(STATUS_TYPES)}")
        for url in [st.get("url", "")] + list(p["probe_urls"]):
            if not str(url).startswith(("http://", "https://")):
                raise ConfigError(f"{p['key']}: not an http(s) URL: {url!r}")
        if not p["probe_urls"]:
            raise ConfigError(f"{p['key']}: probe_urls is empty")
        policy = p.get("disclosure_policy", "unknown")
        if policy not in DISCLOSURE_POLICIES:
            raise ConfigError(f"{p['key']}: disclosure_policy must be one of {sorted(DISCLOSURE_POLICIES)}")
    cfg["contact"] = contact
    cfg["_path"] = str(path)
    return cfg


def select_providers(cfg: dict, *, include_unverified: bool = False, only: list[str] | None = None) -> list[dict]:
    providers = cfg.get("providers", [])
    if only:
        wanted = set(only)
        unknown = wanted - {p["key"] for p in providers}
        if unknown:
            raise ConfigError(f"unknown provider keys: {sorted(unknown)}")
        providers = [p for p in providers if p["key"] in wanted]
    if not include_unverified:
        providers = [p for p in providers if p.get("verified")]
    return providers


# --------------------------------------------------------------------------- http
def user_agent(contact: str) -> str:
    return f"status-page-study/0.1 (academic outage-reporting measurement; contact: {contact})"


def http_get(url: str, *, timeout: float, contact: str, max_bytes: int = 5_000_000,
             accept: str = "*/*") -> tuple[int, bytes]:
    """GET a URL. Raises urllib errors for HTTP >= 400 and for network failures."""
    req = urllib.request.Request(url, headers={"User-Agent": user_agent(contact), "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read(max_bytes)


# --------------------------------------------------------------------------- storage
class Store:
    """Append-only JSONL files by kind and UTC day, plus small JSON state files."""

    def __init__(self, root):
        self.root = Path(root)

    def append(self, kind: str, ts: float, records: list[dict]) -> int:
        if not records:
            return 0
        path = self.root / kind / f"{day_of(ts)}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = "".join(json.dumps(r, separators=(",", ":"), ensure_ascii=False) + "\n" for r in records)
        with open(path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
        return len(records)

    def load_state(self, name: str) -> dict:
        path = self.root / "state" / f"{name}.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except json.JSONDecodeError:
            # A corrupt state file must not stop collection; start fresh and keep the evidence.
            path.rename(path.with_suffix(f".corrupt-{int(time.time())}.json"))
            return {}

    def save_state(self, name: str, obj: dict) -> None:
        path = self.root / "state" / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(obj, fh, separators=(",", ":"), ensure_ascii=False)
            os.replace(tmp, path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise


def read_jsonl(root, kind: str, *, first_day: str | None = None, last_day: str | None = None) -> Iterator[dict]:
    """Yield records of one kind, oldest day first, from .jsonl and .jsonl.gz files."""
    folder = Path(root) / kind
    if not folder.is_dir():
        return
    files = sorted(folder.glob("*.jsonl")) + sorted(folder.glob("*.jsonl.gz"))
    files.sort(key=lambda p: p.name)
    for path in files:
        day = path.name[:10]
        if (first_day and day < first_day) or (last_day and day > last_day):
            continue
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue  # a truncated last line must not break analysis
