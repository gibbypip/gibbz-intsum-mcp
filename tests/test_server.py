"""Tests for gibbz-intsum-mcp against the repo's invented Contoso fixture issues.

Unit tests call the queries through file_fetch; the end-to-end test serves the fixture folder over
HTTP and drives the real server over stdio with the MCP client. Each check has a control that
must come out the other way.

Run: python mcp/tests/test_server.py   (needs the mcp package installed)
"""
import asyncio, functools, http.server, json, os, shutil, sys, tempfile, threading, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(os.path.dirname(HERE), "src")
# The standalone package repo carries a copy of the fixtures (tools/mcp_export.py); the site repo
# reads its own.
FIX = os.path.join(HERE, "fixtures")
if not os.path.isdir(FIX):
    FIX = os.path.join(os.path.dirname(os.path.dirname(HERE)), "tests", "fixtures", "content", "intsum")
sys.path.insert(0, PKG)
from gibbz_intsum_mcp import api  # noqa: E402


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def build_api_dir():
    """A folder laid out like /intsum: the fixture issues, judgments.json, an index.json and the
    country briefs (country/<slug>.json)."""
    d = tempfile.mkdtemp(prefix="intsum-mcp-")
    dates = sorted(f[:-5] for f in os.listdir(FIX) if len(f) == 15 and f.endswith(".json"))
    for f in [f"{x}.json" for x in dates] + ["judgments.json"]:
        shutil.copy(os.path.join(FIX, f), d)
    shutil.copytree(os.path.join(FIX, "country"), os.path.join(d, "country"))
    idx = []
    for x in dates:
        doc = load(os.path.join(d, f"{x}.json"))
        idx.append({"date": x, "url": doc["url"], "bluf": doc["bluf"], "items": len(doc["items"])})
    with open(os.path.join(d, "index.json"), "w", encoding="utf-8") as f:
        json.dump({"product": "gib.bz INTSUM", "issues": idx}, f)
    return d, dates


class Queries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir, cls.dates = build_api_dir()
        cls.f = staticmethod(api.file_fetch(cls.dir))  # a plain function, not a bound method
        cls.newest = load(os.path.join(cls.dir, f"{cls.dates[-1]}.json"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_latest(self):
        r = api.latest(self.f)
        self.assertEqual(r["date"], self.dates[-1])
        self.assertEqual([i["id"] for i in r["items"]], [i["id"] for i in self.newest["items"]])
        self.assertEqual(r["attribution"]["license"], "CC BY 4.0")
        self.assertEqual(r["attribution"]["tlp"], "TLP:CLEAR")
        self.assertTrue(all(i["url"].startswith(self.newest["url"] + "#") for i in r["items"]))

    def test_latest_audience(self):
        aud = next(iter(self.newest["audiences"]))
        r = api.latest(self.f, aud)
        self.assertEqual(r["lede"], self.newest["audiences"][aud]["lede"])
        with self.assertRaises(ValueError):  # control: an audience the issue lacks
            api.latest(self.f, "astronauts")

    def test_issue_hunts_trim_does_not_touch_cache(self):
        date = next(x for x in self.dates if any(b.get("type") == "hunt" and b.get("sigma")
                    for it in load(os.path.join(self.dir, f"{x}.json"))["items"]
                    for b in it["blocks"]))
        cached = {}
        f = lambda p: cached.setdefault(p, self.f(p))  # noqa: E731
        hunts = lambda d: [b for it in d["items"] for b in it["blocks"] if b.get("type") == "hunt"]  # noqa: E731
        slim = api.get_issue(f, date)  # the default leaves every form of the rule out
        self.assertTrue(hunts(slim) and all(not set(api.HUNT_RULE_KEYS) & set(b) for b in hunts(slim)))
        self.assertTrue(all(b.get("hypothesis") and b.get("look_for") for b in hunts(slim)))  # the prose stays
        self.assertEqual(slim["hunts_note"], api.HUNTS_NOTE)
        full = api.get_issue(f, date, include_hunts=True)  # control: asked for, the rules are there
        self.assertTrue(all("sigma" in b and "rule" in b for b in hunts(full)))
        self.assertNotIn("hunts_note", full)
        again = api.get_issue(f, date)  # and trimming one read never trimmed the cached issue
        self.assertEqual(json.dumps(api.get_issue(f, date, include_hunts=True)), json.dumps(full))
        self.assertEqual(again["hunts_note"], api.HUNTS_NOTE)
        with self.assertRaises(ValueError):
            api.get_issue(f, "../judgments")

    def test_search_finds_only_published_text(self):
        r = api.search(self.f, "contoso gateway")
        self.assertTrue(r["results"])
        for h in r["results"]:
            doc = json.dumps(load(os.path.join(self.dir, f"{h['date']}.json")), ensure_ascii=False)
            self.assertIn(json.dumps(h["title"], ensure_ascii=False)[1:-1], doc)
            for part in h.get("snippet", "").strip(".").split("..."):
                self.assertIn(json.dumps(part.strip(), ensure_ascii=False)[1:-1][:60], doc)
        self.assertFalse(api.search(self.f, "zxqv-not-in-any-issue")["results"])  # control
        self.assertFalse([h for h in api.search(self.f, "contoso", desk="ai")["results"] if h.get("desk") != "ai"])
        future = api.search(self.f, "contoso", since="2099-01-01")
        self.assertEqual(future["issues_scanned"], 0)

    def test_judgments_status_matches_scorecard_rule(self):
        log = load(os.path.join(self.dir, "judgments.json"))
        allj = api.list_judgments(self.f)["judgments"]
        self.assertEqual(len(allj), len(log["judgments"]))
        for st in {j["status"] for j in allj}:
            got = api.list_judgments(self.f, status=st)["judgments"]
            self.assertTrue(got and all(j["status"] == st for j in got))
        with self.assertRaises(ValueError):  # control: an unknown status is refused, not an empty list
            api.list_judgments(self.f, status="no-such-status")
        fc = api.list_judgments(self.f, kind="forecast")["judgments"]
        self.assertTrue(fc and all(j["kind"] == "forecast" for j in fc))

    def test_tracker(self):
        slug = next(it["tracker"] for x in self.dates
                    for it in load(os.path.join(self.dir, f"{x}.json"))["items"] if it.get("tracker"))
        r = api.get_tracker(self.f, slug)
        self.assertTrue(r["items"] and all(i["tracker"] == slug for i in r["items"]))
        with self.assertRaises(api.NotFound):  # control: a slug nothing is tracked under
            api.get_tracker(self.f, "nothing-tracked-here")
        with self.assertRaises(ValueError):
            api.get_tracker(self.f, "../etc")

    def test_country(self):
        """Geopolitics items carry `country`; search filters on it and get_tracker matches it even
        when the item's tracker is something else. The fixture's invented state is registered for
        the test only."""
        geo = [(x, it) for x in self.dates for it in load(os.path.join(self.dir, f"{x}.json"))["items"]
               if it.get("country")]
        self.assertTrue(geo, "fixtures need a geopolitics item with a country")
        slug = geo[0][1]["country"]
        word = max(geo[0][1]["title"].split(), key=len).lower().strip(".,:;'\"")
        api.COUNTRIES[slug] = slug.title()
        d = tempfile.mkdtemp(prefix="intsum-mcp-country-")
        try:
            r = api.search(self.f, word, country=slug)
            self.assertTrue(r["results"] and all(h["kind"] == "item" and h["country"] == slug for h in r["results"]))
            other = [h for h in api.search(self.f, "contoso")["results"] if h.get("country") != slug]
            self.assertTrue(other)  # control: without the filter, other items come back
            self.assertFalse(api.search(self.f, "contoso", country=slug)["results"] and
                             any(h.get("country") != slug for h in api.search(self.f, "contoso", country=slug)["results"]))
            with self.assertRaises(ValueError):  # an unknown state is refused, not an empty list
                api.search(self.f, word, country="atlantis")
            # A copy where the item's tracker differs from its country: get_tracker still finds it.
            for x in self.dates:
                shutil.copy(os.path.join(self.dir, f"{x}.json"), d)
            shutil.copy(os.path.join(self.dir, "judgments.json"), d)
            shutil.copy(os.path.join(self.dir, "index.json"), d)
            for x in self.dates:
                p = os.path.join(d, f"{x}.json")
                doc = load(p)
                for it in doc["items"]:
                    if it.get("country") == slug:
                        it["tracker"] = "some-other-topic"
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(doc, f)
            f2 = api.file_fetch(d)
            t = api.get_tracker(f2, slug)
            self.assertEqual(t["country"], slug.title())
            self.assertEqual(len(t["items"]), len(geo))
            self.assertTrue(all(i["country"] == slug and i["tracker"] == "some-other-topic" for i in t["items"]))
            quiet = api.get_tracker(self.f, "syria")  # a tracked state with nothing published: a note, not NotFound
            self.assertEqual((quiet["items"], quiet["country"]), ([], "Syria"))
            self.assertIn("No items or judgments filed under Syria", quiet["note"])
            # Every tracked state has a page (its brief), so even a quiet one keeps its link and is
            # pointed at the brief; the state with items gets no such note.
            self.assertEqual(quiet["url"], "https://gib.bz/tracking/syria")
            self.assertIn("country_brief", quiet["note"])
            self.assertNotIn("note", t)
        finally:
            api.COUNTRIES.pop(slug, None)
            shutil.rmtree(d, ignore_errors=True)
        with self.assertRaises(ValueError):  # and once unregistered, the invented state is refused again
            api.search(self.f, word, country=slug)

    def test_country_brief(self):
        """country_brief returns the published baseline: page anchors made absolute, the organs
        placeholder replaced, part narrowing it, and the state's items only on 'all'."""
        brief = load(os.path.join(self.dir, "country", "fixtureland.json"))
        api.COUNTRIES["fixtureland"] = "Fixtureland"
        try:
            r = api.country_brief(self.f, "fixtureland")
            self.assertEqual((r["country"], r["updated"], r["url"]),
                             ("Fixtureland", brief["updated"], "https://gib.bz/tracking/fixtureland"))
            md = "\n".join(s["markdown"] for s in r["sections"])
            self.assertIn("](https://gib.bz/tracking/fixtureland#doc-fx-nss-2025)", md)
            self.assertNotIn("](#doc-", md)  # control: the source has relative anchors
            self.assertIn("](#doc-", json.dumps(brief))
            self.assertNotIn("{{organs}}", md)
            self.assertEqual([o["organ"] for o in r["organs"]], [o["organ"] for o in brief["organs"]])
            self.assertEqual([o["basis"] for o in r["organs"]], [1, 3])
            self.assertEqual(r["documents"][0]["link"], "https://gib.bz/tracking/fixtureland#doc-fx-nss-2025")
            self.assertEqual(r["documents"][1]["sha256"], brief["documents"][1]["sha256"])
            self.assertEqual(r["not_archived"], brief["missing"])
            self.assertTrue(r["items"] and all(i["country"] == "fixtureland" for i in r["items"]))
            self.assertEqual((r["attribution"]["license"], r["attribution"]["tlp"]), ("CC BY 4.0", "TLP:CLEAR"))
            # part narrows: organs only, no items scan
            o = api.country_brief(self.f, "fixtureland", part="organs")
            self.assertIn("organs", o)
            self.assertFalse({"sections", "documents", "items"} & o.keys())
            with self.assertRaises(ValueError):
                api.country_brief(self.f, "fixtureland", part="everything")
            # A tracked state with no brief file is NotFound naming the state; an unknown one is refused.
            with self.assertRaises(api.NotFound) as cm:
                api.country_brief(self.f, "syria")
            self.assertIn("Syria", str(cm.exception))
        finally:
            api.COUNTRIES.pop("fixtureland", None)
        with self.assertRaises(ValueError):
            api.country_brief(self.f, "fixtureland")

    def test_scorecard(self):
        r = api.get_scorecard(self.f)
        log = load(os.path.join(self.dir, "judgments.json"))
        self.assertEqual(r["stats"], log["stats"])
        self.assertEqual(sum(r["by_kind_and_status"].values()), len(log["judgments"]))


    def test_affected_by(self):
        r = api.affected_by(self.f, ["Contoso"])
        self.assertEqual(len(r["affected"]), len(self.dates))  # one Contoso Gateway entry per issue
        self.assertEqual({a["cves"][0] for a in r["affected"]}, {"CVE-2026-90001"})
        self.assertEqual(r["issues_with_affects_data"], len(self.dates))
        self.assertIsNone(r["note"])
        self.assertTrue(r["also_noted_mentions"])  # "Contoso releases Gateway 9.5 ..." headlines
        # controls: another vendor, and part of a word, match nothing
        self.assertEqual(api.affected_by(self.f, ["Fabrikam"])["affected"], [])
        self.assertEqual(api.affected_by(self.f, ["Conto"])["affected"], [])
        # every word must be present: "Contoso Router" names a product the issues don't list
        self.assertEqual(api.affected_by(self.f, ["Contoso Router"])["affected"], [])
        self.assertEqual(len(api.affected_by(self.f, ["gateway contoso"])["affected"]), len(self.dates))
        with self.assertRaises(ValueError):
            api.affected_by(self.f, ["  ", "--"])

    def test_affected_by_since_and_coverage(self):
        r = api.affected_by(self.f, ["Contoso"], since=self.dates[-2])
        self.assertEqual(sorted(a["date"] for a in r["affected"]), self.dates[-2:])
        with self.assertRaises(ValueError):
            api.affected_by(self.f, ["Contoso"], since="last week")
        # an issue with no affects data shows up in coverage, so empty isn't read as all clear
        docs = {d: load(os.path.join(self.dir, f"{d}.json")) for d in self.dates}
        for it in docs[self.dates[0]]["items"]:
            it.pop("affects", None)
        f = lambda p: docs[p[:-5]] if p[:-5] in docs else self.f(p)  # noqa: E731
        r = api.affected_by(f, ["Contoso"])
        self.assertEqual(r["issues_with_affects_data"], len(self.dates) - 1)
        self.assertIsNotNone(r["note"])

    def test_patch_queue_dedups_newest_wins(self):
        r = api.patch_queue(self.f, today="2026-12-10")
        self.assertEqual(r["count"], 1)  # six issues, one product and CVE set
        row = r["queue"][0]
        self.assertEqual((row["date"], row["kev_due"], row["severity"]), (self.dates[-1], "2026-12-29", "CRITICAL"))
        self.assertFalse(row["kev_overdue"])
        self.assertTrue(api.patch_queue(self.f, today="2026-12-30")["queue"][0]["kev_overdue"])  # control
        self.assertEqual(api.patch_queue(self.f, products=["Fabrikam"])["count"], 0)
        self.assertEqual(api.patch_queue(self.f, products=["Contoso"])["count"], 1)

    def test_patch_queue_order(self):
        def e(product, exploited=False, kev=None, cve="CVE-2026-10000"):
            x = {"vendor": "Acme", "product": product, "cves": [cve], "exploited": exploited}
            return {**x, "kev_due": kev} if kev else x
        def item(n, sev, ents):
            return {"id": f"i{n}", "title": f"t{n}", "severity": sev, "blocks": [], "affects": ents}
        docs = {
            "2026-12-02": {"date": "2026-12-02", "url": "u2", "items": [
                item(1, "CRITICAL", [e("A")]),
                item(2, "LOW", [e("B", True, "2026-12-20")]),
                item(3, "MEDIUM", [e("C", True, "2026-12-15")]),
                item(4, "HIGH", [e("D", True, "2026-12-15")])]},
            "2026-12-01": {"date": "2026-12-01", "url": "u1", "items": [
                item(5, "CRITICAL", [e("F")]),                       # ties A, older: after A
                item(6, "CRITICAL", [e("C", True, "2026-12-01")]),   # same as C: dropped, newest wins
                item(7, "LOW", [e("C", False, None, "CVE-2026-20000")])]},  # other CVE: its own row
        }
        index = {"issues": [{"date": d} for d in docs]}
        f = lambda p: index if p == "index.json" else docs[p[:-5]]  # noqa: E731
        r = api.patch_queue(f, today="2026-12-10")
        self.assertEqual([(q["product"], q["date"]) for q in r["queue"]],
                         [("D", "2026-12-02"), ("C", "2026-12-02"), ("B", "2026-12-02"),
                          ("A", "2026-12-02"), ("F", "2026-12-01"), ("C", "2026-12-01")])
        self.assertEqual(r["queue"][-1]["cves"], ["CVE-2026-20000"])
        r = api.patch_queue(f, today="2026-12-10", limit=2)
        self.assertEqual((len(r["queue"]), r["count"], r["truncated"]), (2, 6, True))

    def test_check_cve(self):
        r = api.check_cve(self.f, " cve-2026-90001 ")
        self.assertEqual(r["cve"], "CVE-2026-90001")
        self.assertEqual(len(r["items"]), len(self.dates))
        self.assertTrue(all(i["affects"] and i["url"] for i in r["items"]))
        self.assertTrue(r["also_noted"])  # "Researchers question Contoso's CVE-2026-90001 timeline"
        with self.assertRaises(api.NotFound):  # control: a well-formed id no issue mentions
            api.check_cve(self.f, "CVE-2026-99999")
        with self.assertRaises(ValueError):
            api.check_cve(self.f, "90001")


    def test_inputs_refused_not_silently_empty(self):
        # a date with the right shape but no such day is refused everywhere a date is taken
        for bad in ("2026-13-45", "2026-02-30"):
            with self.assertRaises(ValueError):
                api.get_issue(self.f, bad)
            with self.assertRaises(ValueError):
                api.search(self.f, "contoso", since=bad)
            with self.assertRaises(ValueError):
                api.patch_queue(self.f, since=bad)
            with self.assertRaises(ValueError):
                api.changes_since(self.f, bad)
        self.assertTrue(api.search(self.f, "contoso", since="2026-02-28")["results"])  # control: a real date
        # an unknown judgment filter is an error, not an empty list
        for kw in ({"status": "nonsense"}, {"kind": "prophecy"}, {"tracker": "../x"}):
            with self.assertRaises(ValueError):
                api.list_judgments(self.f, **kw)
        counts = api.get_scorecard(self.f)["by_kind_and_status"]
        self.assertEqual(api.list_judgments(self.f, status="open")["count"],  # control: a known status
                         counts.get("forecast:open", 0) + counts.get("assessment:open", 0))
        self.assertGreater(api.list_judgments(self.f, status="open")["count"], 0)
        # the product list is capped; the cap itself is allowed
        with self.assertRaises(ValueError):
            api.affected_by(self.f, ["Contoso"] * (api.MAX_PRODUCTS + 1))
        self.assertEqual(len(api.affected_by(self.f, ["Contoso"] * api.MAX_PRODUCTS)["affected"]), len(self.dates))

    def docs_fetch(self):
        """Editable copies of the fixture issues and judgment log, served like the API."""
        docs = {d: load(os.path.join(self.dir, f"{d}.json")) for d in self.dates}
        log = load(os.path.join(self.dir, "judgments.json"))
        index = load(os.path.join(self.dir, "index.json"))
        def f(p):
            if p == "index.json":
                return index
            if p == "judgments.json":
                return log
            if p[:-5] in docs:
                return docs[p[:-5]]
            raise api.NotFound(p)
        return f, docs, log

    def test_get_item(self):
        r = api.get_item(self.f, "2026-12-09", "1", include_hunts=True)
        self.assertEqual(r["item"]["id"], "20261209-01")
        self.assertEqual(api.get_item(self.f, "2026-12-09", "20261209-01", include_hunts=True)["item"], r["item"])
        ids = {s["id"] for s in r["sources"]}
        whole = load(os.path.join(self.dir, "2026-12-09.json"))
        # every cited source and only those: a control source the item never cites stays out
        text = json.dumps(r["item"])
        self.assertTrue(ids and all(f"{i}]" in text or f"{i}," in text for i in ids))
        self.assertLess(len(ids), len(whole["sources"]))
        self.assertEqual([j["id"] for j in r["judgments"]], ["J-20261209-1"])
        self.assertLess(len(json.dumps(r)), len(json.dumps(whole)))
        slim = api.get_item(self.f, "2026-12-09", "1")  # default: rule bodies left out, with a pointer
        self.assertNotIn('"sigma"', json.dumps(slim["item"]))
        self.assertEqual(slim["hunts_note"], api.HUNTS_NOTE)
        self.assertIn('"sigma"', text)  # control: the full read keeps the rules
        with self.assertRaises(api.NotFound):
            api.get_item(self.f, "2026-12-09", "7")

    def test_get_hunts(self):
        r = api.get_hunts(self.f, "2026-12-09")
        self.assertEqual(len(r["hunts"]), 2)
        self.assertEqual(len(r["iocs"]), 1)
        self.assertTrue(all(h["sigma"].startswith("title:") for h in r["hunts"]))
        no_kql = [h for h in r["hunts"] if not h["kql"]]
        self.assertTrue(no_kql and all("kql_note" in h for h in no_kql))
        k = api.get_hunts(self.f, "2026-12-09", fmt="kql")
        self.assertTrue(all("sigma" not in h and "splunk" not in h and "kql" in h for h in k["hunts"]))
        # control: the item without hunts or indicators says so instead of returning the other item's
        none = api.get_hunts(self.f, "2026-12-09", item="2")
        self.assertEqual((none["hunts"], none["iocs"]), ([], []))
        self.assertIn("20261209-02", none["note"])
        with self.assertRaises(ValueError):
            api.get_hunts(self.f, "2026-12-09", fmt="yara")

    def test_changes_since(self):
        f, docs, log = self.docs_fetch()
        r = api.changes_since(f, "2026-12-07")
        self.assertEqual([i["date"] for i in r["new_issues"]], ["2026-12-08", "2026-12-09"])  # after, not on
        self.assertEqual({j["id"] for j in r["judgments_issued"]}, {"J-20261208-1", "J-20261208-2",
                                                                    "J-20261209-1", "J-20261209-2"})
        self.assertEqual((r["corrections"], r["judgments_resolved"]), ([], []))
        # a correction to an old issue and a resolution, each dated after `since`, show up;
        # the controls dated on or before it don't
        docs["2026-11-20"]["corrections"] = [{"date": "2026-12-08", "text": "Fixed the fixed version."},
                                             {"date": "2026-12-07", "text": "Old news."}]
        fc = next(j for j in log["judgments"] if j["kind"] == "forecast")
        fc.update({"outcome": "true", "resolved_at": "2026-12-09T10:00:00Z", "resolution_note": "KEV updated"})
        other = next(j for j in log["judgments"] if j["kind"] == "forecast" and j is not fc)
        other.update({"outcome": "false", "resolved_at": "2026-12-06T10:00:00Z"})
        r = api.changes_since(f, "2026-12-07")
        self.assertEqual([(c["issue"], c["text"]) for c in r["corrections"]], [("2026-11-20", "Fixed the fixed version.")])
        self.assertEqual([(j["id"], j["outcome"], j["on"]) for j in r["judgments_resolved"]],
                         [(fc["id"], "true", "2026-12-09")])
        self.assertEqual(api.changes_since(f, "2026-12-09")["new_issues"], [])
        with self.assertRaises(ValueError):
            api.changes_since(f, "yesterday")

    def test_weekly_brief(self):
        r = api.weekly_brief(self.f, "2026-W50")
        self.assertEqual((r["from"], r["to"]), ("2026-12-07", "2026-12-13"))
        self.assertEqual([i["date"] for i in r["issues"]], ["2026-12-07", "2026-12-08", "2026-12-09"])
        self.assertEqual(r["items_by_severity"], {"LOW": 4, "HIGH": 1, "CRITICAL": 1})
        self.assertEqual([(i["severity"], i["date"]) for i in r["high_and_critical"]],
                         [("CRITICAL", "2026-12-09"), ("HIGH", "2026-12-08")])
        doc = load(os.path.join(self.dir, "2026-12-09.json"))
        ex = r["issues"][-1]["executive"]
        self.assertEqual(ex["lede"], doc["audiences"]["executive"]["lede"])  # quoted, not rewritten
        self.assertEqual(len(r["judgments_issued"]), 6)
        # a date inside the week and 'latest' name the same week; the week before is different
        self.assertEqual(api.weekly_brief(self.f, "2026-12-10")["week"], "2026-W50")
        self.assertEqual(api.weekly_brief(self.f)["week"], "2026-W50")
        prev = api.weekly_brief(self.f, "2026-W49")
        self.assertEqual([i["date"] for i in prev["issues"]], ["2026-12-01", "2026-12-03"])
        with self.assertRaises(api.NotFound):
            api.weekly_brief(self.f, "2026-W40")
        for bad in ("2026-W60", "2026-02-30", "last week"):
            with self.assertRaises(ValueError):
                api.weekly_brief(self.f, bad)


class Http(unittest.TestCase):
    """HttpFetch against a slow local server: gzip, parallel batches, and no fetching past one batch."""

    def setUp(self):
        import gzip, time
        state = self.state = {"inflight": 0, "peak": 0, "issues": 0, "gzip": 0, "offer_gzip": True,
                              "offer_etag": True, "304": 0, "full": 0}
        lock = threading.Lock()
        dates = [f"2026-11-{d:02d}" for d in range(1, 13)]
        self.dates = dates

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                name = self.path.lstrip("/")
                if name == "index.json":
                    doc = {"issues": [{"date": d} for d in dates]}
                elif name[:-5] in dates:
                    d = name[:-5]
                    doc = {"date": d, "url": f"u/{d}", "items": [
                        {"id": d.replace("-", "") + "-01", "title": "alpha" if d == dates[-1] else "beta",
                         "blocks": []}]}
                    with lock:
                        state["issues"] += 1
                        state["inflight"] += 1
                        state["peak"] = max(state["peak"], state["inflight"])
                    time.sleep(0.15)
                    with lock:
                        state["inflight"] -= 1
                else:
                    self.send_response(404); self.end_headers(); return
                body = json.dumps(doc).encode()
                etag = '"%08x"' % (hash(body) & 0xFFFFFFFF)
                if state["offer_etag"] and (self.headers.get("If-None-Match") or "").replace("W/", "") == etag:
                    with lock:
                        state["304"] += 1
                    self.send_response(304); self.end_headers(); return
                with lock:
                    state["full"] += 1
                self.send_response(200)
                if state["offer_etag"]:
                    self.send_header("ETag", "W/" + etag)  # weak, as nginx sends it after gzip
                if state["offer_gzip"] and "gzip" in (self.headers.get("Accept-Encoding") or ""):
                    body = gzip.compress(body)
                    self.send_header("Content-Encoding", "gzip")
                    with lock:
                        state["gzip"] += 1
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def test_parallel_gzip(self):
        r = api.search(api.HttpFetch(self.base), "beta")
        self.assertEqual((r["issues_scanned"], len(r["results"])), (12, 11))
        self.assertEqual(self.state["issues"], 12)
        self.assertGreater(self.state["peak"], 1)  # issues came down at the same time
        self.assertEqual(self.state["gzip"], 13)   # index and every issue, compressed

    def test_expired_cache_revalidates(self):
        import time
        f = api.HttpFetch(self.base, ttl=1)
        first = api.search(f, "beta")
        time.sleep(1.1)  # now everything is stale at once
        self.state["peak"] = 0
        again = api.search(f, "beta")
        self.assertEqual(again["results"], first["results"])
        self.assertEqual(self.state["304"], 13)   # index and all 12 issues: not modified
        self.assertEqual(self.state["full"], 13)  # only the first search downloaded
        self.assertEqual(f.stats, {"downloads": 13, "not_modified": 13})
        self.assertGreater(self.state["peak"], 1)  # stale issues are revalidated in parallel too

    def test_ttl_zero_fetches_each_issue_once_per_call(self):
        f = api.HttpFetch(self.base, ttl=0)  # caching off: every call goes to the server...
        api.search(f, "beta")
        self.assertEqual(self.state["issues"], 12)  # ...but one search reads each issue once
        api.search(f, "beta")
        self.assertEqual(self.state["issues"], 24)  # control: the next call does go back to the server

    def test_no_etag_downloads_again(self):  # control: without an ETag there is nothing to revalidate
        import time
        self.state["offer_etag"] = False
        f = api.HttpFetch(self.base, ttl=1)
        api.search(f, "beta")
        time.sleep(1.1)
        api.search(f, "beta")
        self.assertEqual((self.state["304"], self.state["full"]), (0, 26))

    def test_one_worker_is_sequential(self):  # control for the peak above
        class One(api.HttpFetch):
            WORKERS = 1
        api.search(One(self.base), "beta")
        self.assertEqual(self.state["peak"], 1)

    def test_plain_server(self):  # control: a server that doesn't compress still parses
        self.state["offer_gzip"] = False
        r = api.search(api.HttpFetch(self.base), "alpha")
        self.assertEqual(r["results"][0]["date"], self.dates[-1])
        self.assertEqual(self.state["gzip"], 0)

    def test_early_stop_reads_one_batch(self):
        r = api.search(api.HttpFetch(self.base), "alpha", limit=1)  # the newest issue answers it
        self.assertEqual(len(r["results"]), 1)
        self.assertEqual(self.state["issues"], api.HttpFetch.WORKERS)  # not all 12


class EndToEnd(unittest.TestCase):
    """The real server over stdio, reading the fixture folder over HTTP."""

    def test_stdio(self):
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
        except ImportError:
            self.skipTest("mcp not installed")
        d, dates = build_api_dir()
        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass
        handler = functools.partial(Quiet, directory=d)
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        env = {**os.environ, "GIBBZ_INTSUM_URL": f"http://127.0.0.1:{httpd.server_port}", "PYTHONPATH": PKG}
        params = StdioServerParameters(command=sys.executable, args=["-m", "gibbz_intsum_mcp.server"], env=env)

        async def run():
            async with stdio_client(params) as (r, w):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    listed = (await s.list_tools()).tools
                    names = sorted(t.name for t in listed)
                    hints = {t.name: t.annotations for t in listed}
                    res = await s.call_tool("latest", {})
                    bad = await s.call_tool("get_issue", {"date": "1999-01-01"})
                    aff = await s.call_tool("affected_by", {"products": ["Contoso Gateway"]})
                    one = await s.call_tool("get_issue", {"date": "latest", "item": "1"})
                    return names, res, bad, aff, one, hints

        def payload(res):
            sc = getattr(res, "structuredContent", None) or getattr(res, "structured_content", None)
            if sc is not None:
                return sc.get("result", sc)
            return json.loads(res.content[0].text)

        try:
            names, res, bad, aff, one, hints = asyncio.run(run())
        finally:
            httpd.shutdown()
            httpd.server_close()
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(names, ["affected_by", "changes_since", "check_cve", "country_brief", "get_hunts", "get_issue",
                                 "get_scorecard", "get_tracker", "latest", "list_judgments", "patch_queue",
                                 "search", "weekly_brief"])
        self.assertEqual(payload(one)["item"]["id"], f"{dates[-1].replace('-', '')}-01")
        # every tool tells clients it only reads (1.x and 2.x spell the hints differently)
        def hint(a, snake):
            camel = snake.split("_")[0] + "".join(w.title() for w in snake.split("_")[1:])
            return getattr(a, snake, None) if hasattr(a, snake) else getattr(a, camel, None)
        for name, a in hints.items():
            self.assertIsNotNone(a, name)
            self.assertEqual((hint(a, "read_only_hint"), hint(a, "destructive_hint")), (True, False), name)
        self.assertEqual(len(payload(aff)["affected"]), len(dates))  # a list argument survives the wire
        self.assertEqual(payload(res)["date"], dates[-1])
        self.assertEqual(payload(bad)["error"], "not_found")  # control: an issue that doesn't exist
        self.assertIn("1999-01-01", payload(bad)["detail"])

    def test_stdio_site_down(self):
        """gib.bz unreachable: a tool answers with an error result instead of failing the call."""
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
        except ImportError:
            self.skipTest("mcp not installed")
        import socket
        with socket.socket() as sock:  # a port nothing listens on
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = {**os.environ, "GIBBZ_INTSUM_URL": f"http://127.0.0.1:{port}", "PYTHONPATH": PKG}
        params = StdioServerParameters(command=sys.executable, args=["-m", "gibbz_intsum_mcp.server"], env=env)

        async def run():
            async with stdio_client(params) as (r, w):
                async with ClientSession(r, w) as s:
                    init = await s.initialize()
                    return init, await s.call_tool("latest", {})

        init, res = asyncio.run(run())
        info = getattr(init, "server_info", None) or getattr(init, "serverInfo", None)
        from gibbz_intsum_mcp import __version__
        self.assertEqual(info.version, __version__)  # the package's version on both SDKs, not mcp's
        text = res.content[0].text
        self.assertEqual(json.loads(text)["error"], "unavailable")


if __name__ == "__main__":
    unittest.main(verbosity=1)
