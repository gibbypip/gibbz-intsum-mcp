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
    """A folder laid out like /intsum: the fixture issues, judgments.json and an index.json."""
    d = tempfile.mkdtemp(prefix="intsum-mcp-")
    dates = sorted(f[:-5] for f in os.listdir(FIX) if len(f) == 15 and f.endswith(".json"))
    for f in [f"{x}.json" for x in dates] + ["judgments.json"]:
        shutil.copy(os.path.join(FIX, f), d)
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
        slim = api.get_issue(f, date, include_hunts=False)
        self.assertTrue(hunts(slim) and all("sigma" not in b for b in hunts(slim)))
        full = api.get_issue(f, date)  # control: the full read still has the rules
        self.assertTrue(all("sigma" in b for b in hunts(full)))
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
        self.assertFalse(api.list_judgments(self.f, status="no-such-status")["judgments"])  # control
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

    def test_scorecard(self):
        r = api.get_scorecard(self.f)
        log = load(os.path.join(self.dir, "judgments.json"))
        self.assertEqual(r["stats"], log["stats"])
        self.assertEqual(sum(r["by_kind_and_status"].values()), len(log["judgments"]))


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
                    names = sorted(t.name for t in (await s.list_tools()).tools)
                    res = await s.call_tool("latest", {})
                    bad = await s.call_tool("get_issue", {"date": "1999-01-01"})
                    return names, res, bad

        def payload(res):
            sc = getattr(res, "structuredContent", None) or getattr(res, "structured_content", None)
            if sc is not None:
                return sc.get("result", sc)
            return json.loads(res.content[0].text)

        try:
            names, res, bad = asyncio.run(run())
        finally:
            httpd.shutdown()
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(names, ["get_issue", "get_scorecard", "get_tracker", "latest", "list_judgments", "search"])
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
        if hasattr(init, "server_info"):  # mcp 2.x reports the package version
            self.assertEqual(info.version, __version__)
        text = res.content[0].text
        self.assertEqual(json.loads(text)["error"], "unavailable")


if __name__ == "__main__":
    unittest.main(verbosity=1)
