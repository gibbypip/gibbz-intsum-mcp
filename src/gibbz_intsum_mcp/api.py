"""Read-only client for the gib.bz INTSUM JSON API, and the queries the MCP tools answer.

Every answer is built from the published JSON (index.json, <date>.json, judgments.json), so it
can say nothing the published issue doesn't. Each result carries the attribution the license
asks for (CC BY 4.0) and the TLP marking.

The functions take a `fetch(path) -> dict` callable, so tests run against fixture files.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from . import __version__

DEFAULT_BASE = "https://gib.bz/intsum"
USER_AGENT = f"gibbz-intsum-mcp/{__version__} (+https://gib.bz/intsum)"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
# Keys inside a block that hold machine content (rules, queries), not prose to search.
SKIP_KEYS = {"sigma", "queries", "rule_digest", "type", "id"}

Fetch = Callable[[str], dict]


class NotFound(Exception):
    pass


class HttpFetch:
    """GET <base>/<path> as JSON, cached in memory for `ttl` seconds. One request at a time."""

    def __init__(self, base: str | None = None, ttl: float | None = None, timeout: float = 20):
        self.base = (base or os.environ.get("GIBBZ_INTSUM_URL") or DEFAULT_BASE).rstrip("/")
        self.ttl = float(os.environ.get("GIBBZ_INTSUM_TTL", 300) if ttl is None else ttl)
        self.timeout = timeout
        self._cache: dict[str, tuple[float, dict]] = {}
        self._lock = threading.Lock()

    def __call__(self, path: str) -> dict:
        with self._lock:
            hit = self._cache.get(path)
            if hit and time.monotonic() - hit[0] < self.ttl:
                return hit[1]
            req = urllib.request.Request(f"{self.base}/{path}",
                                         headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    data = json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    raise NotFound(path) from None
                raise
            self._cache[path] = (time.monotonic(), data)
            return data


def file_fetch(root: str) -> Fetch:
    """Fetch from a folder laid out like the API (tests, or a local copy of content/intsum)."""
    def fetch(path: str) -> dict:
        p = os.path.join(root, path)
        if not os.path.isfile(p):
            raise NotFound(path)
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return fetch


def scan_limit() -> int:
    return max(1, int(os.environ.get("GIBBZ_INTSUM_SCAN", 30)))


# ---------- helpers ----------

def attribution(doc: dict) -> dict:
    lic = doc.get("license") or {}
    return {"publisher": "gib.bz INTSUM",
            "license": lic.get("name") if isinstance(lic, dict) else lic,
            "license_url": lic.get("url") if isinstance(lic, dict) else None,
            "tlp": "TLP:" + str(doc.get("tlp") or "CLEAR").removeprefix("TLP:"),
            "note": "Citations like [S1] refer to the issue's sources list."}


def issues(fetch: Fetch) -> list[dict]:
    """Index entries, newest first."""
    idx = fetch("index.json").get("issues", [])
    return sorted(idx, key=lambda i: i.get("date", ""), reverse=True)


def issue(fetch: Fetch, date: str) -> dict:
    if date == "latest":
        idx = issues(fetch)
        if not idx:
            raise NotFound("no issues published yet")
        date = idx[0]["date"]
    if not DATE_RE.match(date):
        raise ValueError("date must be YYYY-MM-DD or 'latest'")
    try:
        return fetch(f"{date}.json")
    except NotFound:
        raise NotFound(f"no INTSUM issue was published for {date}") from None


def item_url(doc: dict, item_id: str) -> str:
    return f"{doc.get('url', '')}#{item_id}"


def text_of(node: Any, out: list[str] | None = None) -> list[str]:
    """Every prose string inside a block, skipping rule and query bodies."""
    out = [] if out is None else out
    if isinstance(node, str):
        out.append(node)
    elif isinstance(node, list):
        for x in node:
            text_of(x, out)
    elif isinstance(node, dict):
        for k, v in node.items():
            if k not in SKIP_KEYS:
                text_of(v, out)
    return out


def first_action(it: dict) -> str | None:
    """The first step of the item's "What to do" list, with its lead ("Today.")."""
    for b in it.get("blocks", []):
        if b.get("type") == "numbered" and b.get("items"):
            a = b["items"][0]
            if isinstance(a, dict):
                return " ".join(x for x in (a.get("lead"), a.get("text")) if x)
            return str(a)
    return None


def item_summary(doc: dict, it: dict) -> dict:
    return {"id": it.get("id"), "title": it.get("title"), "severity": it.get("severity"),
            "desk": it.get("desk"), "tracker": it.get("tracker"), "audiences": it.get("audiences"),
            "first_action": first_action(it), "url": item_url(doc, it.get("id", ""))}


def snippet(text: str, terms: list[str], width: int = 220) -> str:
    low = text.lower()
    at = min((low.find(t) for t in terms if t in low), default=0)
    start = max(0, at - width // 3)
    s = text[start:start + width].strip()
    return ("..." if start else "") + s + ("..." if start + width < len(text) else "")


def judgment_status(j: dict) -> str:
    """Same rule as the scorecard page: a forecast's outcome, or an assessment's last revisit."""
    if j.get("kind") == "forecast":
        return j.get("outcome") or "open"
    revisits = j.get("revisits") or []
    return (revisits[-1].get("outcome") if revisits else None) or "open"


# ---------- the six queries ----------

def latest(fetch: Fetch, audience: str | None = None) -> dict:
    doc = issue(fetch, "latest")
    out = {"date": doc.get("date"), "url": doc.get("url"), "bluf": doc.get("bluf"),
           "items": [item_summary(doc, it) for it in doc.get("items", [])],
           "judgments": [j.get("id") for j in doc.get("judgments", [])],
           "attribution": attribution(doc)}
    if audience:
        views = doc.get("audiences") or {}
        if audience not in views:
            raise ValueError(f"unknown audience {audience!r}; this issue has: {', '.join(sorted(views))}")
        v = views[audience]
        out["audience"] = audience
        out["lede"] = v.get("lede")
        out["actions"] = [{"item": a.get("item"), "text": a.get("text"),
                           "url": item_url(doc, a.get("item", ""))} for a in v.get("actions", [])]
        mine = {a.get("item") for a in v.get("actions", [])}
        out["items"] = [i for i in out["items"] if audience in (i.get("audiences") or []) or i["id"] in mine]
    return out


def get_issue(fetch: Fetch, date: str, include_hunts: bool = True) -> dict:
    doc = json.loads(json.dumps(issue(fetch, date)))  # a copy, so trimming never touches the cache
    if not include_hunts:
        for it in doc.get("items", []):
            for b in it.get("blocks", []):
                if b.get("type") == "hunt":
                    b.pop("sigma", None)
                    b.pop("queries", None)
    doc["attribution"] = attribution(doc)
    return doc


def search(fetch: Fetch, query: str, desk: str | None = None, since: str | None = None,
           limit: int = 20) -> dict:
    terms = [t for t in query.lower().split() if t]
    if not terms:
        raise ValueError("query is empty")
    if since and not DATE_RE.match(since):
        raise ValueError("since must be YYYY-MM-DD")
    limit = max(1, min(int(limit), 100))
    scanned, hits, lic = 0, [], None
    for entry in issues(fetch)[:scan_limit()]:
        if since and entry.get("date", "") < since:
            break
        doc = fetch(f"{entry['date']}.json")
        lic = lic or doc
        scanned += 1
        for it in doc.get("items", []):
            if desk and it.get("desk") != desk:
                continue
            fields = [it.get("title", "")] + text_of(it.get("blocks", [])) + [it.get("analyst_note") or ""]
            joined = " ".join(fields).lower()
            if all(t in joined for t in terms):
                # quote one published field verbatim: the one holding the most query words
                best = max(fields, key=lambda s: sum(t in s.lower() for t in terms))
                hits.append({"kind": "item", "date": doc.get("date"), **item_summary(doc, it),
                             "snippet": snippet(best, terms)})
        for n in doc.get("noted", []):
            if desk and n.get("desk") != desk:
                continue
            text = f"{n.get('title', '')} {n.get('title_en') or ''} {n.get('publisher', '')}"
            if all(t in text.lower() for t in terms):
                hit = {"kind": "also_noted", "date": doc.get("date"), "title": n.get("title"),
                       "publisher": n.get("publisher"), "desk": n.get("desk"), "url": n.get("url"),
                       "reason": n.get("reason")}
                if n.get("title_en"):  # gib.bz's English rendering of a foreign headline
                    hit["title_en"] = n["title_en"]
                hits.append(hit)
        if len(hits) >= limit:
            break
    return {"query": query, "issues_scanned": scanned, "results": hits[:limit],
            "truncated": len(hits) > limit, "attribution": attribution(lic or {})}


def list_judgments(fetch: Fetch, status: str | None = None, tracker: str | None = None,
                   kind: str | None = None) -> dict:
    log = fetch("judgments.json")
    out = []
    for j in log.get("judgments", []):
        st = judgment_status(j)
        if status and st != status:
            continue
        if tracker and j.get("tracker") != tracker:
            continue
        if kind and j.get("kind") != kind:
            continue
        out.append({**{k: j[k] for k in ("id", "issued", "kind", "text", "confidence", "probability",
                                            "horizon", "resolves", "outcome", "item", "desk", "tracker",
                                            "revisit", "disconfirm", "line", "previous")
                       if j.get(k) is not None},
                    "status": st})
    return {"judgments": out, "count": len(out), "scorecard": "https://gib.bz/intsum/scorecard",
            "attribution": attribution(log)}


def get_scorecard(fetch: Fetch) -> dict:
    log = fetch("judgments.json")
    counts: dict[str, int] = {}
    for j in log.get("judgments", []):
        k = f"{j.get('kind')}:{judgment_status(j)}"
        counts[k] = counts.get(k, 0) + 1
    return {"stats": log.get("stats"), "by_kind_and_status": counts,
            "url": "https://gib.bz/intsum/scorecard", "attribution": attribution(log)}


def get_tracker(fetch: Fetch, slug: str) -> dict:
    if not SLUG_RE.match(slug):
        raise ValueError("tracker slug is lowercase letters, digits and hyphens")
    items, lic, scanned = [], None, 0
    for entry in issues(fetch)[:scan_limit()]:
        doc = fetch(f"{entry['date']}.json")
        lic = lic or doc
        scanned += 1
        items += [{"date": doc.get("date"), **item_summary(doc, it)}
                  for it in doc.get("items", []) if it.get("tracker") == slug]
    js = list_judgments(fetch, tracker=slug)["judgments"]
    if not items and not js:
        raise NotFound(f"no items or judgments tracked as {slug!r} in the last {scanned} issue(s)")
    return {"slug": slug, "url": f"https://gib.bz/tracking/{slug}", "items": items, "judgments": js,
            "issues_scanned": scanned, "attribution": attribution(lic or {})}
