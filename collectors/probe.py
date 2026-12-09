"""Independent HTTP probes: what an outsider sees when requesting a provider's public URLs."""
from __future__ import annotations

import http.client
import socket
import ssl
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .common import user_agent

READ_BYTES = 65_536


def classify_exception(exc: BaseException) -> str:
    """Map a network exception to dns / tls / timeout / refused / reset / other."""
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, socket.gaierror):
        return "dns"
    if isinstance(reason, (ssl.SSLError, ssl.CertificateError)):
        return "tls"
    if isinstance(reason, (socket.timeout, TimeoutError)):
        return "timeout"
    if isinstance(reason, ConnectionRefusedError):
        return "refused"
    if isinstance(reason, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, http.client.HTTPException)):
        return "reset"
    return "other"


def probe_once(url: str, *, timeout: float, contact: str) -> dict:
    """One GET. Returns {t: start epoch, s: HTTP status or None, ms: elapsed, e: error class or None}.

    HTTP error statuses (4xx, 5xx) are responses, not network errors: they come back in `s`.
    """
    started = time.time()
    t0 = time.perf_counter()
    status, err = None, None
    req = urllib.request.Request(url, headers={"User-Agent": user_agent(contact), "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            resp.read(READ_BYTES)
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            exc.read(READ_BYTES)
        except Exception:
            pass
    except Exception as exc:  # noqa: BLE001 - every failure must become a data point
        err = classify_exception(exc)
    return {"t": round(started, 3), "s": status, "ms": round((time.perf_counter() - t0) * 1000), "e": err}


def is_bad(rec: dict) -> bool:
    """A probe counts as a failure on any network error or HTTP 5xx."""
    return rec.get("e") is not None or (rec.get("s") or 0) >= 500


def probe_all(providers: list[dict], *, contact: str, timeout: float = 10.0, workers: int = 16) -> list[dict]:
    jobs = [(p["key"], i, url) for p in providers for i, url in enumerate(p["probe_urls"])]
    if not jobs:
        return []

    def run(job):
        key, idx, url = job
        rec = probe_once(url, timeout=timeout, contact=contact)
        return {"p": key, "i": idx, **rec}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(run, jobs))
