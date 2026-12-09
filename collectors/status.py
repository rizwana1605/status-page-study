"""Status collector: what each provider says on its public status page.

Three feed types are supported:
  statuspage  Atlassian Statuspage JSON API (<url>/api/v2/incidents.json)
  rss         RSS or Atom feed
  gcp         Google Cloud's incidents.json

Every change to an incident is stored as an append-only record, together with the time WE first
saw it (`first_seen_at`). That time matters: Statuspage lets operators backdate `created_at`, so
our own first observation is the conservative acknowledgement time.
"""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET

from .common import http_get, parse_time

BACKFILL_DAYS = 90        # on the first poll of a provider, skip items older than this
PRUNE_DAYS = 90           # forget items that left the feed and are older than this
MAX_TEXT = 4000           # cap on free text stored per feed item


# --------------------------------------------------------------------------- parsers
def statuspage_url(base: str) -> str:
    return base.rstrip("/") + "/api/v2/incidents.json"


def parse_statuspage(doc: dict) -> list[dict]:
    if not isinstance(doc, dict) or "incidents" not in doc:
        raise ValueError("not a Statuspage incidents.json document")
    items = []
    for inc in doc["incidents"]:
        iid = inc.get("id")
        if not iid:
            continue
        updates = [u for u in (inc.get("incident_updates") or []) if isinstance(u, dict)]
        payload = {
            "name": inc.get("name"),
            "impact": inc.get("impact"),
            "status": inc.get("status"),
            "created_at": inc.get("created_at"),
            "started_at": inc.get("started_at"),
            "resolved_at": inc.get("resolved_at"),
            "updated_at": inc.get("updated_at"),
            "shortlink": inc.get("shortlink"),
            "components": [c.get("name") for c in (inc.get("components") or []) if isinstance(c, dict)],
            "updates": [
                {
                    "id": u.get("id"),
                    "status": u.get("status"),
                    "created_at": u.get("created_at"),
                    "display_at": u.get("display_at"),
                    "body": (u.get("body") or "")[:MAX_TEXT],
                }
                for u in updates
            ],
        }
        version = inc.get("updated_at") or f"{inc.get('status')}:{len(updates)}"
        items.append({
            "id": str(iid),
            "version": str(version),
            "event_ts": parse_time(inc.get("created_at") or inc.get("started_at")),
            "payload": payload,
        })
    return items


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_feed(data: bytes) -> list[dict]:
    """RSS 2.0 or Atom. Each item or entry is immutable, keyed by guid / id / link."""
    head = data[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise ValueError("feed declares a DOCTYPE or entity; refusing to parse it")
    root = ET.fromstring(data)
    items = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        fields: dict[str, str] = {}
        for child in el:
            name = _local(child.tag)
            if name == "link":
                fields.setdefault("link", (child.get("href") or (child.text or "")).strip())
            elif name in ("title", "guid", "id", "pubDate", "published", "updated", "description", "summary", "content"):
                fields.setdefault(name, (child.text or "").strip())
        published = fields.get("pubDate") or fields.get("published") or fields.get("updated")
        iid = fields.get("guid") or fields.get("id") or fields.get("link") or f"{fields.get('title', '')}|{published or ''}"
        text = fields.get("description") or fields.get("summary") or fields.get("content") or ""
        items.append({
            "id": iid,
            "version": "1",
            "event_ts": parse_time(published),
            "payload": {
                "title": fields.get("title"),
                "published": published,
                "link": fields.get("link"),
                "description": text[:MAX_TEXT],
            },
        })
    return items


def parse_gcp(doc) -> list[dict]:
    if not isinstance(doc, list):
        raise ValueError("not a Google Cloud incidents.json list")
    items = []
    for inc in doc:
        iid = inc.get("id")
        if not iid:
            continue
        updates = [u for u in (inc.get("updates") or []) if isinstance(u, dict)]
        payload = {k: inc.get(k) for k in (
            "number", "begin", "created", "end", "modified", "external_desc",
            "service_name", "service_key", "severity", "status_impact", "uri")}
        payload["updates"] = [
            {"id": u.get("created"), "status": u.get("status"), "created_at": u.get("created"),
             "body": (u.get("text") or "")[:MAX_TEXT]}
            for u in updates
        ]
        version = inc.get("modified") or inc.get("end") or str(len(updates))
        items.append({
            "id": str(iid),
            "version": str(version),
            "event_ts": parse_time(inc.get("begin") or inc.get("created")),
            "payload": payload,
        })
    return items


def fetch_items(provider: dict, *, contact: str, timeout: float = 20.0) -> list[dict]:
    st = provider["status"]
    kind = st["type"]
    if kind == "statuspage":
        _, body = http_get(statuspage_url(st["url"]), timeout=timeout, contact=contact, accept="application/json")
        return parse_statuspage(json.loads(body))
    if kind == "rss":
        _, body = http_get(st["url"], timeout=timeout, contact=contact, accept="application/rss+xml, application/atom+xml, */*")
        return parse_feed(body)
    if kind == "gcp":
        _, body = http_get(st["url"], timeout=timeout, contact=contact, accept="application/json")
        return parse_gcp(json.loads(body))
    raise ValueError(f"unknown status type {kind!r}")


# --------------------------------------------------------------------------- polling
def poll_status(provider: dict, prev_state: dict | None, ts: float, *, contact: str,
                timeout: float = 20.0) -> tuple[list[dict], dict]:
    """Fetch one provider's feed and diff it against what we already stored.

    Returns (new records, new state). Raises on any fetch or parse error; the caller keeps
    the old state in that case, so nothing is lost.
    """
    items = fetch_items(provider, contact=contact, timeout=timeout)
    state = prev_state or {"initialized": False, "items": {}}
    first_poll = not state.get("initialized")
    known_items = state.get("items", {})
    new_items = dict(known_items)
    records = []
    cutoff = ts - BACKFILL_DAYS * 86400

    for it in items:
        known = known_items.get(it["id"])
        if known and known.get("version") == it["version"]:
            continue
        if first_poll and it["event_ts"] is not None and it["event_ts"] < cutoff:
            new_items[it["id"]] = {"version": it["version"], "first_seen": None, "updates": {}}
            continue
        update_seen = dict(known["updates"]) if known else {}
        for u in it["payload"].get("updates", []):
            uid = str(u.get("id"))
            if uid and uid != "None" and uid not in update_seen:
                update_seen[uid] = round(ts, 3)
        first_seen = (known or {}).get("first_seen") or round(ts, 3)
        records.append({
            "seen_at": round(ts, 3),
            "p": provider["key"],
            "src": provider["status"]["type"],
            "id": it["id"],
            "is_new": known is None,
            "backfill": first_poll,
            "first_seen_at": first_seen,
            "update_first_seen": update_seen,
            "item": it["payload"],
        })
        new_items[it["id"]] = {"version": it["version"], "first_seen": first_seen, "updates": update_seen}

    current = {it["id"] for it in items}
    for iid in list(new_items):
        entry = new_items[iid]
        if iid not in current and (entry.get("first_seen") is None or ts - entry["first_seen"] > PRUNE_DAYS * 86400):
            del new_items[iid]
    return records, {"initialized": True, "items": new_items, "last_ok": round(ts, 3)}
