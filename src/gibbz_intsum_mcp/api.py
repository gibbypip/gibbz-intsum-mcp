"""Read-only client for the gib.bz INTSUM JSON API, and the queries the MCP tools answer.

Every answer is built from the published JSON (index.json, <date>.json, judgments.json), so it
can say nothing the published issue doesn't. Each result carries the attribution the license
asks for (CC BY 4.0) and the TLP marking.

The functions take a `fetch(path) -> dict` callable, so tests run against fixture files.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date as Date, datetime, timedelta, timezone
from typing import Any, Callable

from . import __version__

DEFAULT_BASE = "https://gib.bz/intsum"
USER_AGENT = f"gibbz-intsum-mcp/{__version__} (+https://gib.bz/intsum)"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
# Keys inside a block that hold machine content (rules, queries), not prose to search.
SKIP_KEYS = {"sigma", "queries", "rule_digest", "type", "id"}
# The states the geopolitics desk keeps country files for. A geopolitics item carries one of
# these as `country`. The site repo's tools/validate.py fails if this drifts from its config.
COUNTRIES = {
    "russia": "Russia", "china": "China", "iran": "Iran", "north-korea": "North Korea", "israel": "Israel",
    "india": "India", "belarus": "Belarus", "turkey": "Turkey", "saudi-arabia": "Saudi Arabia",
    "uae": "United Arab Emirates", "qatar": "Qatar", "egypt": "Egypt", "iraq": "Iraq", "syria": "Syria",
}


def check_country(country: str) -> str:
    # An unknown country would silently match nothing, which reads as "nothing happened there".
    if country not in COUNTRIES:
        raise ValueError(f"country must be one of {', '.join(COUNTRIES)}")
    return country

Fetch = Callable[[str], dict]


class NotFound(Exception):
    pass


class HttpFetch:
    """GET <base>/<path> as JSON (gzip when the server offers it), cached in memory for `ttl` seconds.
    After that, a cached response is revalidated with its ETag: a 304 keeps it without a download.
    The lock guards only the cache, so `many` can fetch several issues at once."""
    WORKERS = 6

    def __init__(self, base: str | None = None, ttl: float | None = None, timeout: float = 20):
        self.base = (base or os.environ.get("GIBBZ_INTSUM_URL") or DEFAULT_BASE).rstrip("/")
        self.ttl = float(os.environ.get("GIBBZ_INTSUM_TTL", 300) if ttl is None else ttl)
        self.timeout = timeout
        self._cache: dict[str, tuple[float, dict, str | None]] = {}  # path -> (fetched, data, etag)
        self._lock = threading.Lock()
        self.stats = {"downloads": 0, "not_modified": 0}

    def fresh(self, path: str) -> bool:
        hit = self._cache.get(path)
        return bool(hit) and time.monotonic() - hit[0] < self.ttl

    def __call__(self, path: str) -> dict:
        with self._lock:
            hit = self._cache.get(path)
            if hit and time.monotonic() - hit[0] < self.ttl:
                return hit[1]
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json", "Accept-Encoding": "gzip"}
        if hit and hit[2]:
            headers["If-None-Match"] = hit[2]
        req = urllib.request.Request(f"{self.base}/{path}", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                body = r.read()
                etag = r.headers.get("ETag")
                if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                    body = gzip.decompress(body)
        except urllib.error.HTTPError as e:
            if e.code == 304 and hit:
                with self._lock:
                    self._cache[path] = (time.monotonic(), hit[1], hit[2])
                    self.stats["not_modified"] += 1
                return hit[1]
            if e.code == 404:
                raise NotFound(path) from None
            raise
        data = json.loads(body.decode("utf-8"))
        with self._lock:
            self._cache[path] = (time.monotonic(), data, etag)
            self.stats["downloads"] += 1
        return data

    def many(self, paths: list[str]) -> dict:
        """Fetch several stale paths at once; returns {path: data} for those it got. The caller uses
        these directly, so even with ttl=0 nothing is downloaded twice. Errors surface on the
        caller's own fetch of a path missing from the result."""
        todo = [p for p in paths if not self.fresh(p)]
        if len(todo) < 2:
            return {}
        got = {}
        with ThreadPoolExecutor(max_workers=min(self.WORKERS, len(todo))) as pool:
            for p, fut in [(p, pool.submit(self, p)) for p in todo]:
                try:
                    got[p] = fut.result()
                except Exception:  # noqa: BLE001 - reported by the caller's own fetch
                    pass
        return got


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


def is_date(s: str | None) -> bool:
    """A real calendar date written YYYY-MM-DD (2026-13-45 has the shape but isn't one)."""
    if not (isinstance(s, str) and DATE_RE.match(s)):
        return False
    try:
        Date.fromisoformat(s)
    except ValueError:
        return False
    return True


def issue(fetch: Fetch, date: str) -> dict:
    if date == "latest":
        idx = issues(fetch)
        if not idx:
            raise NotFound("no issues published yet")
        date = idx[0]["date"]
    if not is_date(date):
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
            "desk": it.get("desk"), "tracker": it.get("tracker"), "country": it.get("country"),
            "audiences": it.get("audiences"),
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


# ---------- the queries ----------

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


def get_issue(fetch: Fetch, date: str, include_hunts: bool = False) -> dict:
    doc = json.loads(json.dumps(issue(fetch, date)))  # a copy, so trimming never touches the cache
    if not include_hunts and sum(trim_hunts(it.get("blocks", [])) for it in doc.get("items", [])):
        doc["hunts_note"] = HUNTS_NOTE
    doc["attribution"] = attribution(doc)
    return doc


def search(fetch: Fetch, query: str, desk: str | None = None, since: str | None = None,
           limit: int = 20, country: str | None = None) -> dict:
    """country keeps items filed under that state. Also-noted rows carry no country, so a
    country search returns items only."""
    terms = [t for t in query.lower().split() if t]
    if not terms:
        raise ValueError("query is empty")
    if country:
        check_country(country)
    limit = max(1, min(int(limit), 100))
    scanned, hits, lic = 0, [], None
    for doc in scan(fetch, since):
        lic = lic or doc
        scanned += 1
        for it in doc.get("items", []):
            if desk and it.get("desk") != desk:
                continue
            if country and it.get("country") != country:
                continue
            fields = [it.get("title", "")] + text_of(it.get("blocks", [])) + [it.get("analyst_note") or ""]
            joined = " ".join(fields).lower()
            if all(t in joined for t in terms):
                # quote one published field verbatim: the one holding the most query words
                best = max(fields, key=lambda s: sum(t in s.lower() for t in terms))
                hits.append({"kind": "item", "date": doc.get("date"), **item_summary(doc, it),
                             "snippet": snippet(best, terms)})
        for n in doc.get("noted", []) if not country else []:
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


JUDGMENT_STATUSES = ("open", "true", "false", "held", "revised", "withdrawn", "unresolvable")
JUDGMENT_KINDS = ("forecast", "assessment")


def list_judgments(fetch: Fetch, status: str | None = None, tracker: str | None = None,
                   kind: str | None = None) -> dict:
    # An unknown filter would silently match nothing, which reads as "no judgments".
    if status and status not in JUDGMENT_STATUSES:
        raise ValueError(f"status must be one of {', '.join(JUDGMENT_STATUSES)}")
    if kind and kind not in JUDGMENT_KINDS:
        raise ValueError(f"kind must be one of {', '.join(JUDGMENT_KINDS)}")
    if tracker and not SLUG_RE.match(tracker):
        raise ValueError("tracker slug is lowercase letters, digits and hyphens")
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


# ---------- what items affect (the issue's "affects" data) ----------
#
# Each item lists what it affects: vendor, product, versions, fix, CVEs, exploitation and the
# CISA KEV due date, every value checked against the item's sources before publication. Issues
# before the field shipped have none; results say how many of the scanned issues carry it.

CVE_RE = re.compile(r"^CVE-\d{4}-\d{4,7}$", re.I)
SEV_RANK = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}
MAX_PRODUCTS = 500


def words(s: str) -> list[str]:
    """Lowercase word tokens: ".NET Framework" -> ["net", "framework"], "FortiOS 7.4" -> ["fortios", "7.4"]."""
    return re.findall(r"[a-z0-9]+(?:\.[a-z0-9]+)*", s.lower())


def matcher(products: list[str]):
    """Each term matches an entry when all its words are among the entry's vendor and product words,
    so "Fortinet" matches every Fortinet product and "Exchange Server" matches "Microsoft Exchange
    Server". Returns a function entry -> the first term that matched, or None."""
    if len(products) > MAX_PRODUCTS:
        raise ValueError(f"give at most {MAX_PRODUCTS} vendor or product names")
    terms = [(p, set(words(p))) for p in products if words(p)]
    if not terms:
        raise ValueError("give at least one vendor or product name")

    def match(e: dict) -> str | None:
        have = set(words(f"{e.get('vendor', '')} {e.get('product', '')}"))
        return next((p for p, w in terms if w <= have), None)
    return match


def scan(fetch: Fetch, since: str | None):
    """Recent issues, newest first, down to `since`, at most GIBBZ_INTSUM_SCAN of them. A fetcher with
    `many` gets each batch at once; a caller that stops early leaves at most one batch unread."""
    if since and not is_date(since):
        raise ValueError("since must be a date, YYYY-MM-DD")
    paths = [f"{e['date']}.json" for e in issues(fetch)[:scan_limit()]
             if not since or e.get("date", "") >= since]
    step = getattr(fetch, "WORKERS", 1)
    for i in range(0, len(paths), step):
        got = fetch.many(paths[i:i + step]) if hasattr(fetch, "many") else {}
        for p in paths[i:i + step]:
            yield got[p] if p in got else fetch(p)


def affected_row(doc: dict, it: dict, e: dict) -> dict:
    return {"date": doc.get("date"), "item": it.get("id"), "title": it.get("title"),
            "severity": it.get("severity"), "url": item_url(doc, it.get("id", "")),
            "first_action": first_action(it),
            **{k: e.get(k) for k in ("vendor", "product", "versions", "fixed", "cves", "exploited", "kev_due")
               if e.get(k) is not None}}


def coverage(docs: list[dict]) -> dict:
    """How many scanned issues carry affects data, so an empty answer isn't read as "all clear"."""
    with_data = [d.get("date") for d in docs if any("affects" in it for it in d.get("items", []))]
    return {"issues_scanned": len(docs), "issues_with_affects_data": len(with_data),
            "note": "Issues published before items carried affects data are not matched; search covers their text."
            if len(with_data) < len(docs) else None}


def affected_by(fetch: Fetch, products: list[str], since: str | None = None) -> dict:
    match = matcher(products)
    docs, hits, mentions = [], [], []
    for doc in scan(fetch, since):
        docs.append(doc)
        for it in doc.get("items", []):
            for e in it.get("affects") or []:
                term = match(e)
                if term:
                    hits.append({"matched": term, **affected_row(doc, it, e)})
        # Also noted rows have no structured data: report headline mentions separately.
        for n in doc.get("noted", []):
            text = set(words(f"{n.get('title', '')} {n.get('title_en') or ''}"))
            term = next((p for p in products if words(p) and set(words(p)) <= text), None)
            if term:
                mentions.append({"matched": term, "date": doc.get("date"), "title": n.get("title_en") or n.get("title"),
                                 "publisher": n.get("publisher"), "url": n.get("url"), "reason": n.get("reason")})
    return {"products": products, "affected": hits, "also_noted_mentions": mentions, **coverage(docs),
            "attribution": attribution(docs[0] if docs else {})}


def patch_queue(fetch: Fetch, since: str | None = None, products: list[str] | None = None,
                limit: int = 50, today: str | None = None) -> dict:
    """Every affected product in recent issues, one row per product and CVE set (the newest issue's
    entry wins), ordered: reported exploited first, then the earliest KEV due date, then severity."""
    match = matcher(products) if products else None
    today = today or datetime.now(timezone.utc).date().isoformat()
    limit = max(1, min(int(limit), 200))
    docs, rows, seen = [], [], set()
    for doc in scan(fetch, since):
        docs.append(doc)
        for it in doc.get("items", []):
            for e in it.get("affects") or []:
                if match and not match(e):
                    continue
                key = (str(e.get("vendor", "")).lower(), str(e.get("product", "")).lower(),
                       tuple(sorted(c.upper() for c in e.get("cves") or [])))
                if key in seen:  # newest first, so an older issue's entry for the same thing is skipped
                    continue
                seen.add(key)
                row = affected_row(doc, it, e)
                if e.get("kev_due"):
                    row["kev_overdue"] = e["kev_due"] < today
                rows.append(row)
    rows.sort(key=lambda r: r.get("date") or "", reverse=True)  # stable sorts: newest is the last tiebreak
    rows.sort(key=lambda r: (not r.get("exploited"), r.get("kev_due") or "9999-99-99",
                             SEV_RANK.get(r.get("severity"), 9)))
    return {"queue": rows[:limit], "count": len(rows), "truncated": len(rows) > limit, "as_of": today,
            "order": "reported exploited first, then earliest KEV due date, then severity, then newest",
            **coverage(docs), "attribution": attribution(docs[0] if docs else {})}


def check_cve(fetch: Fetch, cve: str) -> dict:
    if not CVE_RE.match(cve.strip()):
        raise ValueError("cve must look like CVE-2026-12345")
    cve = cve.strip().upper()
    docs, items, noted = [], [], []
    for doc in scan(fetch, None):
        docs.append(doc)
        for it in doc.get("items", []):
            entries = [e for e in it.get("affects") or [] if cve in (c.upper() for c in e.get("cves") or [])]
            named = cve in " ".join([it.get("title", "")] + text_of(it.get("blocks", []))).upper()
            if entries or named:
                items.append({"date": doc.get("date"), **item_summary(doc, it),
                              "affects": [{k: e[k] for k in ("vendor", "product", "versions", "fixed", "exploited", "kev_due")
                                           if e.get(k) is not None} for e in entries]})
        for n in doc.get("noted", []):
            if cve in f"{n.get('title', '')} {n.get('title_en') or ''}".upper():
                noted.append({"date": doc.get("date"), "title": n.get("title_en") or n.get("title"),
                              "publisher": n.get("publisher"), "url": n.get("url"), "reason": n.get("reason")})
    if not items and not noted:
        raise NotFound(f"{cve} is not in the last {len(docs)} issue(s)")
    return {"cve": cve, "items": items, "also_noted": noted, "issues_scanned": len(docs),
            "attribution": attribution(docs[0] if docs else {})}


CITE_RE = re.compile(r"\[(S\d+(?:\s*,\s*S\d+)*)\]")
HUNT_FORMATS = ("all", "sigma", "splunk", "kql")


def find_item(doc: dict, item: str) -> dict:
    """An item by full id (20261209-01) or by its number in the issue (01 or 1)."""
    want = item.strip()
    for it in doc.get("items", []):
        iid = it.get("id", "")
        if want == iid or (want.isdigit() and iid.rsplit("-", 1)[-1].lstrip("0") == want.lstrip("0")):
            return it
    raise NotFound(f"no item {item!r} in the {doc.get('date')} issue; it has "
                   f"{', '.join(i.get('id', '') for i in doc.get('items', []))}")


def cited(node: Any) -> list[str]:
    """Source ids cited as [S1] or [S1, S4] anywhere in the prose, in first-cited order."""
    ids = [x.strip() for s in text_of(node) for g in CITE_RE.findall(s) for x in g.split(",")]
    return list(dict.fromkeys(ids))


HUNT_RULE_KEYS = ("rule", "sigma", "queries", "rule_digest")  # the detection in four forms
HUNTS_NOTE = "Hunt rules (Sigma, SPL, KQL) left out to save space: call get_hunts for them."


def trim_hunts(blocks: list[dict]) -> int:
    """Keep each hunt's hypothesis, look-fors, data sources and techniques; drop the rule bodies.
    Returns how many hunts were trimmed."""
    n = 0
    for b in blocks:
        if b.get("type") == "hunt":
            n += any(k in b for k in HUNT_RULE_KEYS)
            for k in HUNT_RULE_KEYS:
                b.pop(k, None)
    return n


def get_item(fetch: Fetch, date: str, item: str, include_hunts: bool = False) -> dict:
    """One item with only the sources it cites and the judgments it carries."""
    doc = issue(fetch, date)
    it = json.loads(json.dumps(find_item(doc, item)))
    trimmed = 0 if include_hunts else trim_hunts(it.get("blocks", []))
    ids = cited([it.get("blocks", []), it.get("analyst_note") or ""])
    log = fetch("judgments.json").get("judgments", [])
    out = {"date": doc.get("date"), "url": item_url(doc, it.get("id", "")), "item": it,
           "sources": [s for s in doc.get("sources", []) if s.get("id") in ids],
           "judgments": [{k: j[k] for k in ("id", "kind", "text", "confidence", "probability", "horizon",
                                           "revisit", "disconfirm") if j.get(k) is not None}
                         | {"status": judgment_status(j)}
                         for j in log if j.get("item") == it.get("id")],
           "attribution": attribution(doc)}
    if doc.get("corrections"):
        out["corrections"] = doc["corrections"]
    if trimmed:
        out["hunts_note"] = HUNTS_NOTE
    return out


def get_hunts(fetch: Fetch, date: str = "latest", item: str | None = None, fmt: str = "all") -> dict:
    """Hunt hypotheses with their Sigma rule and SPL/KQL queries, and the IOC tables, for an issue or
    one item. fmt picks the rule formats returned: all, sigma, splunk or kql."""
    if fmt not in HUNT_FORMATS:
        raise ValueError(f"format must be one of {', '.join(HUNT_FORMATS)}")
    doc = issue(fetch, date)
    its = [find_item(doc, item)] if item else doc.get("items", [])
    hunts, iocs = [], []
    for it in its:
        base = {"item": it.get("id"), "title": it.get("title"), "url": item_url(doc, it.get("id", ""))}
        for b in it.get("blocks", []):
            if b.get("type") == "hunt":
                h = {**base, **{k: b[k] for k in ("hypothesis", "look_for", "data_sources", "techniques")
                                if k in b}}
                q = b.get("queries") or {}
                if fmt in ("all", "sigma") and b.get("sigma"):
                    h["sigma"] = b["sigma"]
                for lang in ("splunk", "kql"):
                    if fmt in ("all", lang):
                        h[lang] = q.get(lang)
                        if not q.get(lang) and (q.get("notes") or {}).get(lang):
                            h[f"{lang}_note"] = "this rule did not convert to " + lang.upper()
                hunts.append(h)
            elif b.get("type") == "ioc_table":
                iocs.append({**base, "caption": b.get("caption"), "columns": b.get("columns"),
                             "rows": b.get("rows")})
    out = {"date": doc.get("date"), "hunts": hunts, "iocs": iocs, "attribution": attribution(doc)}
    if not hunts and not iocs:
        out["note"] = "no hunts or indicators in " + (f"item {its[0].get('id')}" if item else "this issue")
    else:
        out["note"] = "Published as written in the issue; test each rule against your own logs before deploying it."
    return out


def day(ts: str | None) -> str:
    return (ts or "")[:10]


def changes_since(fetch: Fetch, since: str) -> dict:
    """What a reader who last looked on `since` hasn't seen: issues published after it, corrections
    dated after it, and judgments issued, resolved or revisited after it."""
    if not is_date(since):
        raise ValueError("since must be a date, YYYY-MM-DD: the date you last read")
    new, corrections, scanned, lic = [], [], 0, None
    for doc in scan(fetch, None):
        lic = lic or doc
        scanned += 1
        if doc.get("date", "") > since:
            new.append({"date": doc.get("date"), "url": doc.get("url"), "bluf": doc.get("bluf"),
                        "items": [item_summary(doc, it) for it in doc.get("items", [])]})
        corrections += [{"issue": doc.get("date"), "url": doc.get("url"), **c}
                        for c in doc.get("corrections") or [] if c.get("date", "") > since]
    log = fetch("judgments.json").get("judgments", [])
    brief = lambda j: {k: j[k] for k in ("id", "kind", "text") if j.get(k)}  # noqa: E731
    resolved = [{**brief(j), "outcome": j["outcome"], "on": day(j.get("resolved_at")),
                 "note": j.get("resolution_note")}
                for j in log if j.get("outcome") and day(j.get("resolved_at")) > since]
    revisited = [{**brief(j), "outcome": r.get("outcome"), "on": day(r.get("at")), "note": r.get("note")}
                 for j in log for r in j.get("revisits") or [] if day(r.get("at")) > since]
    return {"since": since, "new_issues": sorted(new, key=lambda x: x["date"]),
            "corrections": sorted(corrections, key=lambda c: c.get("date", "")),
            "judgments_issued": [brief(j) for j in log if j.get("issued", "") > since],
            "judgments_resolved": resolved, "judgments_revisited": revisited,
            "issues_scanned": scanned,
            "note": f"Corrections are read from the last {scanned} issue(s).",
            "attribution": attribution(lic or {})}


def iso_week(week: str) -> tuple[str, str, str]:
    """'2026-W50', a date inside the week, or 'latest' -> (label, monday, sunday)."""
    m = re.match(r"^(\d{4})-W(\d{2})$", week)
    if m:
        try:
            mon = Date.fromisocalendar(int(m[1]), int(m[2]), 1)
        except ValueError:
            raise ValueError(f"no such week {week!r}") from None
    elif DATE_RE.match(week):
        try:
            d = Date.fromisoformat(week)
        except ValueError:
            raise ValueError(f"no such date {week!r}") from None
        mon = d - timedelta(days=d.weekday())
    else:
        raise ValueError("week is 'latest', an ISO week like 2026-W50, or a date in the week")
    y, w, _ = mon.isocalendar()
    return f"{y}-W{w:02d}", mon.isoformat(), (mon + timedelta(days=6)).isoformat()


def weekly_brief(fetch: Fetch, week: str = "latest") -> dict:
    """The executive view of every issue in one ISO week (Monday to Sunday), with the week's high and
    critical items and its judgments. Each part is quoted from the issues; nothing is summarized."""
    idx = issues(fetch)
    if week == "latest":
        if not idx:
            raise NotFound("no issues published yet")
        week = idx[0]["date"]
    label, start, end = iso_week(week)
    days = sorted(e["date"] for e in idx if start <= e.get("date", "") <= end)
    if not days:
        raise NotFound(f"no INTSUM issues in {label} ({start} to {end})")
    out_issues, top, counts = [], [], {}
    got = fetch.many([f"{d}.json" for d in days]) if hasattr(fetch, "many") else {}
    docs = {d: got.get(f"{d}.json") or fetch(f"{d}.json") for d in days}
    for d in days:
        doc = docs[d]
        ex = (doc.get("audiences") or {}).get("executive")
        titles = {it.get("id"): it.get("title") for it in doc.get("items", [])}
        out_issues.append({"date": d, "url": doc.get("url"), "bluf": doc.get("bluf"),
                           "executive": {"lede": ex.get("lede"),
                                         "actions": [{"item": a.get("item"), "title": titles.get(a.get("item")),
                                                      "text": a.get("text"), "url": item_url(doc, a.get("item", ""))}
                                                     for a in ex.get("actions", [])]} if ex else None})
        for it in doc.get("items", []):
            sev = it.get("severity") or "UNRATED"
            counts[sev] = counts.get(sev, 0) + 1
            if sev in ("CRITICAL", "HIGH"):
                top.append({"date": d, **item_summary(doc, it)})
    top.sort(key=lambda i: (SEV_RANK.get(i.get("severity"), 9), i["date"]))
    log = fetch("judgments.json").get("judgments", [])
    inweek = lambda s: start <= s <= end  # noqa: E731
    return {"week": label, "from": start, "to": end, "issues": out_issues,
            "items_by_severity": counts, "high_and_critical": top,
            "judgments_issued": [{k: j[k] for k in ("id", "kind", "text") if j.get(k)}
                                 for j in log if inweek(j.get("issued", ""))],
            "judgments_resolved": [{"id": j.get("id"), "text": j.get("text"), "outcome": j.get("outcome"),
                                    "on": day(j.get("resolved_at"))}
                                   for j in log if j.get("outcome") and inweek(day(j.get("resolved_at")))],
            "attribution": attribution(docs[days[-1]])}


def get_tracker(fetch: Fetch, slug: str) -> dict:
    if not SLUG_RE.match(slug):
        raise ValueError("tracker slug is lowercase letters, digits and hyphens")
    items, lic, scanned = [], None, 0
    for doc in scan(fetch, None):
        lic = lic or doc
        scanned += 1
        # A country slug also matches items filed under that state on any tracker.
        items += [{"date": doc.get("date"), **item_summary(doc, it)}
                  for it in doc.get("items", []) if slug in (it.get("tracker"), it.get("country"))]
    js = list_judgments(fetch, tracker=slug)["judgments"]
    out = {"slug": slug, "url": f"https://gib.bz/tracking/{slug}", "items": items, "judgments": js,
           "issues_scanned": scanned, "attribution": attribution(lic or {})}
    if slug in COUNTRIES:
        # A tracked state with nothing published is an answer (quiet), not an unknown slug.
        out["country"] = COUNTRIES[slug]
        if not items and not js:
            # Only items filed under the state carry its country; others (an actors item on one of
            # its services, say) can still mention it, so point at search instead of saying "nothing".
            # The tracking page still exists: it carries the state's baseline (country_brief).
            out["note"] = (f"No items or judgments filed under {COUNTRIES[slug]} in the last {scanned} issue(s). "
                           f"Items on other desks may still mention it: search for \"{COUNTRIES[slug]}\" "
                           f"or its agencies. country_brief has the state's baseline.")
        return out
    if not items and not js:
        raise NotFound(f"no items or judgments tracked as {slug!r} in the last {scanned} issue(s)")
    return out


BRIEF_PARTS = ("all", "sections", "organs", "documents")


def country_brief(fetch: Fetch, country: str, part: str = "all") -> dict:
    """A tracked state's baseline: how it describes its own priorities and cyber activity, the
    organs that conduct operations (each with its attribution basis), and the archived official
    documents it is written from. part narrows it; 'all' adds the state's INTSUM items and judgments."""
    check_country(country)
    if part not in BRIEF_PARTS:
        raise ValueError(f"part must be one of {', '.join(BRIEF_PARTS)}")
    try:
        b = fetch(f"country/{country}.json")
    except NotFound:
        raise NotFound(f"no brief published for {COUNTRIES[country]} yet") from None
    url = b.get("url") or f"https://gib.bz/tracking/{country}"
    # Document references are page anchors (#doc-<id>); make them links a reader can follow.
    absolute = lambda s: s.replace("](#doc-", f"]({url}#doc-") if isinstance(s, str) else s  # noqa: E731
    out = {"country": b.get("name") or COUNTRIES[country], "slug": country, "url": url,
           "updated": b.get("updated"), "about": b.get("about")}
    if part in ("all", "sections"):
        # The site renders the organs list where {{organs}} sits; here it is its own field.
        out["sections"] = [{"title": s.get("title"),
                            "markdown": absolute((s.get("markdown") or "").replace("{{organs}}", "(Listed in organs: part='organs'.)"))}
                           for s in b.get("sections", [])]
    if part in ("all", "organs"):
        out["organs"] = [{k: absolute(v) for k, v in o.items()} for o in b.get("organs", [])]
    if part in ("all", "documents"):
        out["documents"] = [{**d, "link": f"{url}#doc-{d.get('id')}"} for d in b.get("documents", [])]
        out["not_archived"] = b.get("missing", [])
    if part == "all":
        t = get_tracker(fetch, country)
        out["items"], out["judgments"] = t["items"], t["judgments"]
    out["attribution"] = {
        **attribution({"license": {"name": b.get("license"),
                                   "url": "https://creativecommons.org/licenses/by/4.0/"
                                   if b.get("license") == "CC BY 4.0" else None},
                       "tlp": b.get("tlp")}),
        "publisher": "gib.bz INTSUM country brief",
        "note": ("A reference baseline, updated by hand and not gated like a daily issue. Document ids "
                 "like ru-nss-2015 refer to the documents list; quote the issuer's own copy for anything "
                 "you pass on.")}
    return out
