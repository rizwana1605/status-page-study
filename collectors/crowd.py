"""Crowd collector: how often people say a provider is down, from Hacker News (Algolia API).

Privacy: only the item id, creation time and kind (story or comment) are stored. No text, no
usernames. Downdetector and other sites that forbid scraping are not used.
"""
from __future__ import annotations

import json
import os
from urllib.parse import urlencode

from .common import http_get

DEFAULT_HN_URL = "https://hn.algolia.com/api/v1/search_by_date"
LOOKBACK_FIRST_RUN = 3600  # seconds of history on a provider's very first poll


def search_hn(query: str, since_ts: float, *, contact: str, timeout: float = 20.0) -> list[dict]:
    base = os.environ.get("HN_API_URL", DEFAULT_HN_URL)
    params = urlencode({
        "query": query,
        "tags": "(story,comment)",
        "numericFilters": f"created_at_i>={int(since_ts)}",
        "hitsPerPage": 100,
    })
    _, body = http_get(f"{base}?{params}", timeout=timeout, contact=contact, accept="application/json")
    hits = []
    for h in json.loads(body).get("hits", []):
        created = h.get("created_at_i")
        if created is None:
            continue
        kind = "comment" if "comment" in (h.get("_tags") or []) else "story"
        hits.append({"id": str(h.get("objectID")), "t": int(created), "kind": kind})
    return hits


def poll_crowd(provider: dict, prev_state: dict | None, ts: float, *, contact: str,
               timeout: float = 20.0) -> tuple[list[dict], dict]:
    state = prev_state or {}
    since = state.get("last_ts") or int(ts) - LOOKBACK_FIRST_RUN
    last_ids = set(state.get("last_ids", []))
    query = provider.get("crowd_query") or f"{provider['name']} down"
    hits = search_hn(query, since, contact=contact, timeout=timeout)
    # Keep only items at or after `since` (the API should already filter, but never rely on it),
    # and drop the ones already stored at exactly `since`.
    fresh = [h for h in hits if h["t"] >= since and not (h["t"] == since and h["id"] in last_ids)]
    records = [
        {"seen_at": round(ts, 3), "p": provider["key"], "src": "hn", **h}
        for h in sorted(fresh, key=lambda h: (h["t"], h["id"]))
    ]
    newest = max([h["t"] for h in hits], default=since)
    ids_at_newest = sorted({h["id"] for h in hits if h["t"] == newest})
    if newest == since:
        ids_at_newest = sorted(set(ids_at_newest) | last_ids)
    return records, {"last_ts": newest, "last_ids": ids_at_newest}
