"""Offline workflow tests. No network or credential store access."""

import asyncio, contextlib, csv, json, sys, tempfile, unittest, secrets
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import flow, provider, reports, b2b


class Session:
    def __init__(self):
        self.left = 2000
        self.paid = 0
        self.fail = False
        self.rate = 1

    async def call_tool(self, method, arguments):
        report = arguments["report"]
        if method == "get_report_schema":
            spec = [v for v in provider.SPECS.values() if v[0] == report]
            props = {
                k: {}
                for k in [
                    "database",
                    "display_positions_type",
                    "display_limit",
                    "phrase",
                    "target",
                    "display_sort",
                ]
            }
            props["export_columns"] = {
                "items": {"enum": sum([v[2].split() for v in spec], [])}
            }
            result = {
                "parameters": props,
                "price": dict(
                    api_unit=spec[0][1] * self.rate,
                    api_unit_type="basic",
                    per_api_unit="per_line",
                ),
            }
        else:
            assert method == "execute_report"
            self.paid += 1
            if self.fail:
                raise TimeoutError
            p = arguments["params"]
            name = p.get("target", "mill.example")
            kind = next(
                k
                for k, v in provider.SPECS.items()
                if v[0] == report and v[2].split() == p["export_columns"]
            )
            head = ";".join(p["export_columns"])
            url = "https://" + name + "/parts"
            term = "widget parts" if p.get("phrase") == "widget" else "widget service"
            data = {
                "ideas": f"{term};100;24;1;3;0.3;100",
                "serp": f"1;{name};{url}",
                "overview": f"{name};44;240;120;4",
                "top": f"widget;3;80;{url};20;1;0",
                "competitors": "rival.example;0.2;3;10;100;50;0",
                "rank": f"sample;3;80;{url};4;1;20;3;15;0.8;0;123;Organic",
                "pages": f"{url};25;1;18;1;0;0;0;0",
            }[kind]
            charge = provider.SPECS[kind][1]
            self.left -= charge
            result = {
                "data": head + "\n" + data + "\n",
                "metadata": {"usage": dict(api_units=charge, api_units_left=self.left)},
            }
        return SimpleNamespace(structuredContent=result, isError=False)


class TestCommandLine(unittest.TestCase):
    def test_local_plan_and_cancel(self):
        import os, subprocess

        env = {**os.environ, "SEMRUSH_API_KEY": secrets.token_hex(32)}
        script = Path(flow.__file__)
        with tempfile.TemporaryDirectory() as directory:
            task = Path(directory) / "test task"

            def run(cmd, *args):
                return json.loads(
                    subprocess.check_output(
                        [sys.executable, "-B", str(script), cmd, str(task), *args],
                        env=env,
                    )
                )

            self.assertEqual(
                run("init", "--seed", "widget", "--budget", "500")["余额"], "未知"
            )
            path = task / "plan.json"
            path.write_text('{"limit":5}')
            self.assertEqual(run("plan", str(path))["待确认上限"], 100)
            self.assertIn("等待单步确认", run("status"))
            self.assertNotIn("等待单步确认", run("cancel"))
            self.assertFalse((task / "网站架构资料").exists())
            self.assertTrue((task / "进度与额度.html").is_file())


class TestFlow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.api = Session()

        @contextlib.asynccontextmanager
        async def connection(_):
            yield self.api

        self.secret = secrets.token_hex(32)
        for m in (
            patch.object(provider, "connect", connection),
            patch.object(provider, "getkey", return_value=self.secret),
            patch.object(asyncio, "sleep", new_callable=AsyncMock),
        ):
            m.start()
            self.addCleanup(m.stop)
        self.s = dict(
            identity=provider.identity(self.secret),
            seed="widget",
            db="us",
            budget=1000,
            opening=2000,
            step=1,
            bills=[],
            steps=[],
            started="example",
        )

    def approve(self, ticket):
        asyncio.run(
            flow.execute(
                self.s,
                self.path,
                lambda: flow.write(self.path / ".progress.json", self.s),
                ticket,
            )
        )

    def runstep(self, c):
        flow.prepare(self.s, c)
        self.approve(self.s["plan"]["ticket"])
        while self.s.get("screen"):
            b2b.resolve(self.s, self.s["screen"]["ticket"], "skip")

    def test_eight_confirmations(self):
        s = self.s
        for i, config in enumerate(
            [
                {"limit": 5},
                {"terms": ["widget parts"]},
                {"limits": {"widget parts": 3}},
                {"terms": ["widget service"], "limit": 4},
                {"sites": ["mill.example"], "overview": True, "competitors": 2},
                {"limit": 3},
                {"limit": 2},
                {},
            ],
            1,
        ):
            self.assertFalse((self.path / "网站架构资料").exists())
            before = self.api.paid
            flow.prepare(s, config)
            self.assertEqual(before, self.api.paid)
            estimate = flow.summary(s)
            maximum = [100, 0, 60, 40, 100, 30, 20, 0][i - 1]
            self.assertEqual(estimate["本步最多消耗"], maximum)
            self.assertEqual(estimate["按上限执行后账户余额"], self.api.left - maximum)
            self.assertEqual(
                estimate["按上限执行后任务预算"], 1000 - flow.spent(s) - maximum
            )
            with self.assertRaises(provider.Stop):
                self.approve("wrong")
            ticket = s["plan"]["ticket"]
            self.approve(ticket)
            with self.assertRaises(provider.Stop):
                self.approve(ticket)
            self.assertEqual(s["step"], i + 1)
            self.assertEqual(
                flow.summary(s)["本步实扣"], [20, 0, 20, 10, 60, 10, 10, 0][i - 1]
            )
            reports.dashboard(s, self.path, flow.summary(s))
            if i < 8:
                self.assertEqual(s["screen"]["at"], i)
                for stage in [7, 8] if i == 7 else [i]:
                    self.assertEqual(s["screen"]["at"], stage)
                    b2b.scan(s, s["screen"]["ticket"])
                    reports.dashboard(s, self.path, flow.summary(s))
                    b2b.resolve(s, s["screen"]["ticket"], "keep")
        self.assertEqual(flow.balance(s), 1870)
        self.assertEqual(flow.spent(s), 130)
        dest = self.path / "网站架构资料"
        self.assertEqual(sorted(p.name for p in dest.iterdir()), reports.DIRS)
        self.assertEqual(len(list(dest.rglob("*.csv"))), 4)
        with (dest / reports.DIRS[3] / "mill.example.csv").open(
            encoding="utf-8-sig"
        ) as f:
            self.assertEqual(list(csv.reader(f))[1][-3:], ["sample", "3", "C"])
        for p in self.path.rglob("*"):
            if p.is_file():
                self.assertNotIn(self.secret, p.read_text())

    def test_every_selection_shows_projection(self):
        s = self.s
        flow.prepare(s, {"limit": 5})
        first = flow.summary(s)
        self.assertEqual(first["本步最多消耗"], 100)
        self.assertEqual(first["按上限执行后账户余额"], 1900)
        self.assertEqual(first["按上限执行后任务预算"], 900)
        flow.prepare(s, {"limit": 2})
        revised = flow.summary(s)
        self.assertEqual(revised["按上限执行后账户余额"], 1960)
        self.assertEqual(revised["按上限执行后任务预算"], 960)
        reports.dashboard(s, self.path, revised)
        self.assertIn(
            revised["选择后提示"], (self.path / "进度与额度.html").read_text()
        )
        self.assertEqual(self.api.paid, 0)
        self.approve(s["plan"]["ticket"])
        self.assertNotIn("选择后提示", flow.summary(s))
        b2b.resolve(s, s["screen"]["ticket"], "skip")
        flow.prepare(s, {"terms": ["widget parts"]})
        free = flow.summary(s)
        self.assertEqual(free["本步最多消耗"], 0)
        self.assertEqual(free["按上限执行后账户余额"], 1980)
        self.assertEqual(free["按上限执行后任务预算"], 980)

    def test_estimates_without_balance_and_over_limit(self):
        s = self.s
        s["opening"] = None
        flow.prepare(s, {"limit": 50})
        self.assertEqual(flow.summary(s)["按上限执行后账户余额"], "未知")
        self.assertEqual(flow.summary(s)["按上限执行后任务预算"], 0)
        old = s["plan"]["ticket"]
        s["opening"] = 900
        with self.assertRaises(provider.Stop):
            flow.prepare(s, {"limit": 55})
        info = flow.summary(s)
        self.assertEqual(info["本步最多消耗"], 1100)
        self.assertEqual(info["按上限执行后账户余额"], "缺 200")
        self.assertEqual(info["按上限执行后任务预算"], "缺 100")
        with self.assertRaises(provider.Stop):
            self.approve(old)
        flow.prepare(s, {"limit": 10})
        self.assertNotIn("over_limit", s)
        self.assertEqual(self.api.paid, 0)

    def test_b2b_decisions(self):
        for text, level in [
            ("CNC jobs", b2b.REMOVE),
            ("CNC stock price", b2b.REMOVE),
            ("what is CNC", b2b.REVIEW),
            ("cnc machining tolerances", b2b.KEEP),
            ("aluminum stock", b2b.REVIEW),
            ("custom CNC service", b2b.KEEP),
        ]:
            self.assertEqual(b2b.classify(b2b.WORD, text, {})[0], level)
        rules = {
            "protect": ["training equipment"],
            "exclude": ["training", "machine for home"],
        }
        self.assertEqual(
            b2b.classify(b2b.WORD, "training equipment supplier", rules)[0], b2b.KEEP
        )
        self.assertEqual(
            b2b.classify(b2b.WORD, "cnc machine for home", rules)[0], b2b.REMOVE
        )
        self.assertEqual(b2b.classify(b2b.SITE, "www.youtube.com", {})[0], b2b.REVIEW)
        self.assertEqual(
            b2b.classify(b2b.PAGE, "https://factory.example/careers/jobs", {})[0],
            b2b.REMOVE,
        )

    def test_b2b_single_confirmation(self):
        s = self.s
        flow.prepare(s, {"limit": 4})
        self.approve(s["plan"]["ticket"])
        s["bills"][0]["data"].extend(
            [
                [t, "10", "0", "0", "1", "0", "10"]
                for t in ["widget jobs", "what is widget", "widget salary"]
            ]
        )
        saved = json.dumps(s["bills"])
        with self.assertRaises(provider.Stop):
            flow.prepare(s, {"terms": ["widget parts"]})
        t = s["screen"]["ticket"]
        b2b.scan(s, t)
        with self.assertRaises(provider.Stop):
            b2b.resolve(s, t, "suggested")
        t = s["screen"]["ticket"]
        with self.assertRaises(provider.Stop):
            b2b.resolve(s, t, "pick", [99])
        with self.assertRaises(provider.Stop):
            b2b.resolve(s, t, "pick", [1, 2, 3, 4])
        self.assertEqual(len(list(reports.rows(s, "ideas"))), 4)
        b2b.resolve(s, t, "pick", [1])
        self.assertEqual(json.dumps(s["bills"]), saved)
        self.assertEqual(
            [row[0] for _, row in reports.rows(s, "ideas")],
            ["widget parts", "what is widget", "widget salary"],
        )
        with self.assertRaises(provider.Stop):
            flow.prepare(s, {"terms": ["widget jobs"]})
        with self.assertRaises(provider.Stop):
            b2b.resolve(s, t, "keep")
        self.assertEqual(self.api.paid, 1)
        s["b2b"] = "on"
        flow.prepare(s, {"terms": ["widget salary", "widget parts"]})
        self.approve(s["plan"]["ticket"])
        self.assertEqual(s["screen"]["phase"], "review")
        self.assertEqual(s["screen"]["items"][0]["level"], b2b.REVIEW)
        b2b.resolve(s, s["screen"]["ticket"], "pick", [1])
        with self.assertRaises(provider.Stop):
            flow.prepare(s, {"limits": {"widget salary": 10}})
        self.assertEqual(self.api.paid, 1)

    def test_b2b_sites_reprice(self):
        s = self.s
        self.runstep({"limit": 2})
        self.runstep({"terms": ["widget parts"]})
        self.runstep({"limits": {}})
        self.runstep({"terms": ["widget parts"], "limit": 2})
        s["bills"][-1]["data"].append(
            ["2", "other.example", "https://other.example/page"]
        )
        flow.prepare(
            s,
            {
                "sites": ["mill.example", "other.example"],
                "overview": False,
                "competitors": 0,
            },
        )
        self.approve(s["plan"]["ticket"])
        b2b.scan(s, s["screen"]["ticket"])
        b2b.resolve(s, s["screen"]["ticket"], "pick", [2])
        flow.prepare(s, {"limit": 20})
        self.assertEqual(s["plan"]["max"], 200)
        self.assertEqual(flow.jobs(s, {"limit": 20}), [("rank", "mill.example", 20)])

    def test_b2b_export_and_site_filter(self):
        s = self.s
        self.runstep({"limit": 2})
        self.runstep({"terms": ["widget parts"]})
        self.runstep({"limits": {}})
        self.runstep({"terms": ["widget parts"], "limit": 2})
        s["bills"][-1]["data"].append(["2", "youtube.com", "https://youtube.com/watch"])
        b2b.open_gate(s, 4)
        b2b.scan(s, s["screen"]["ticket"])
        yt = next(x["id"] for x in s["screen"]["items"] if x["value"] == "youtube.com")
        b2b.resolve(s, s["screen"]["ticket"], "pick", [yt])
        self.assertNotIn("youtube.com", reports.domains(s))
        self.runstep({"sites": ["mill.example"], "overview": False, "competitors": 0})
        self.runstep({"limit": 3})
        self.runstep({"limit": 3})
        for bill in s["bills"]:
            if bill["job"][0] in ("ideas", "rank", "pages"):
                copy = list(bill["data"][0])
                copy[0] = (
                    "https://mill.example/careers"
                    if bill["job"][0] == "pages"
                    else "widget jobs"
                )
                bill["data"].append(copy)
        b2b.open_gate(s, 8)
        b2b.scan(s, s["screen"]["ticket"])
        with self.assertRaises(provider.Stop):
            flow.prepare(s, {})
        b2b.resolve(s, s["screen"]["ticket"], "suggested")
        self.runstep({})
        dest = self.path / "网站架构资料"
        files = list(dest.rglob("*.csv"))
        self.assertEqual(len(files), 4)
        for f in files:
            text = f.read_text()
            for word in ("widget jobs", "youtube.com", "/careers"):
                self.assertNotIn(word, text)
        self.assertIn("widget jobs", json.dumps(s["bills"]))
        self.assertEqual(len(s["excluded"]), 3)

    def test_scope(self):
        s = self.s
        with self.assertRaises(provider.Stop):
            flow.prepare(s, {"limit": 51})
        s["opening"] = 5
        with self.assertRaises(provider.Stop):
            flow.prepare(s, {"limit": 1})
        s["opening"] = None
        self.assertEqual(flow.summary(s)["余额"], "未知")
        self.runstep({"limit": 2})
        with self.assertRaises(provider.Stop):
            flow.prepare(s, {"terms": ["invented"]})
        self.runstep({"terms": ["widget parts"]})
        self.runstep({"limits": {}})
        self.runstep({"terms": ["widget parts"], "limit": 1})
        with self.assertRaises(provider.Stop):
            flow.prepare(
                s, {"sites": ["unseen.example"], "competitors": 0, "overview": False}
            )
        self.runstep({"sites": ["mill.example"], "competitors": 0, "overview": False})
        self.assertEqual(flow.summary(s)["本步实扣"], 0)

    def test_timeout(self):
        self.api.fail = True
        with self.assertRaises(TimeoutError):
            self.runstep({"limit": 5})
        self.assertIsNotNone(flow.read(self.path / ".progress.json")["pending"])
        with self.assertRaises(provider.Stop):
            self.approve(self.s["plan"]["ticket"])
        self.assertEqual(self.api.paid, 1)

    def test_rate_change(self):
        self.api.rate = 2
        with self.assertRaises(provider.Stop):
            self.runstep({"limit": 2})
        self.assertEqual(self.api.paid, 0)

    def test_ledger_gap(self):
        self.api.left = 1500
        with self.assertRaises(provider.Stop):
            self.runstep({"limit": 2})
        self.assertEqual(flow.spent(self.s), 20)
        self.assertTrue(self.s["hold"])

    def test_interruption(self):
        self.s["bills"] = [{"step": 1, "units": 10, "left": 1990}]
        flow.reconcile_interruption(self.s)
        with self.assertRaises(provider.Stop):
            flow.prepare(self.s, {"limit": 2})

    def test_replan(self):
        flow.prepare(self.s, {"limit": 1})
        token = self.s["plan"]["ticket"]
        flow.prepare(self.s, {"limit": 2})
        with self.assertRaises(provider.Stop):
            self.approve(token)
        self.assertEqual(self.api.paid, 0)


if __name__ == "__main__":
    unittest.main()
