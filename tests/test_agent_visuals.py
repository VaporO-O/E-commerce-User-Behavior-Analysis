"""Offline chart contracts for built-in and user-imported snapshots."""
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from agent import app, visuals
from agent.api import create_app


class VisualTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.client = TestClient(create_app(Path(tmp.name) / "db.sqlite", app.deterministic_answer))
        self.sid = self.client.post("/api/sessions").json()["id"]

    def ask(self, question, **params):
        reply = self.client.post("/api/ask", json={"question": question, **params})
        self.assertEqual(reply.status_code, 200, reply.text[:200])
        return reply.json()

    def test_overview_uses_real_series_and_strict_funnel(self):
        data = self.client.get("/api/dashboard").json()
        daily, funnel, spend, users = data["charts"]
        self.assertEqual(daily["kind"], "line")
        self.assertEqual(len(daily["labels"]), 61)
        self.assertEqual(daily["flags"], ["2019-11-15", "2019-11-16", "2019-11-17"])
        self.assertAlmostEqual(sum(daily["values"]), data["results"][0]["result"]["gmv"])
        self.assertEqual(funnel["kind"], "funnel")
        self.assertEqual(funnel["values"], [53274, 10585, 5493])
        self.assertEqual(users["kind"], "donut")
        self.assertAlmostEqual(sum(spend["values"]), 5172468.08)
        self.assertEqual(sum(users["values"]), 7096)
        self.assertEqual(self.client.get("/assets/index.css").status_code, 200)
        self.assertEqual(self.client.get("/assets/charts.js").status_code, 200)

    def test_sensitivity_saved_without_raw_tool_results(self):
        reply = self.ask("分析 11 月销售额增长的原因，并判断增长是否健康。", session_id=self.sid)
        self.assertEqual(reply["charts"][0]["values"], [27.92, 3.6])
        self.assertEqual(reply["charts"][0]["unit"], "%")
        self.assertEqual(sum(c["kind"] == "line" for c in reply["charts"]), 1)
        saved = self.client.get("/api/sessions/" + self.sid).json()["turns"][0]
        self.assertEqual(saved["charts"], reply["charts"])
        self.assertNotIn("results", saved)
        self.assertIn("sql", saved)

    def test_rank_keeps_order_and_never_invents_a_whole(self):
        reply = self.ask("10月 GMV 最高的前 3 天是哪几天？")
        chart, = reply["charts"]
        self.assertEqual(chart["kind"], "bar")
        self.assertEqual(chart["labels"], [r["dt"] for r in reply["results"][0]["result"]["rows"]])
        self.assertEqual(chart["values"], sorted(chart["values"], reverse=True))
        brands = self.ask("购买用户数最多的前 5 个品牌是哪些？")["charts"]
        self.assertEqual(brands[0]["labels"][0], "samsung")
        self.assertEqual(brands[0]["values"][0], 1765)

    def test_import_uses_verified_total_and_restores_grouped_values(self):
        data = "日期,地区,金额\n2025-01-01,华东,2\n2025-01-02,华北,3\n2025-02-01,华东,6\n2025-02-02,华南,1\n"
        sid = self.client.post("/api/sources", files={"file": ("销售.csv", data)}).json()["id"]
        pie, = self.ask("按地区汇总金额并计算占比", source_id=sid, session_id=self.sid)["charts"]
        self.assertEqual(pie["kind"], "donut")
        self.assertEqual(pie["labels"], ["华东", "华北", "华南"])
        self.assertEqual(pie["values"], [8, 3, 1])
        trend, = self.ask("按月汇总金额并分析环比", source_id=sid)["charts"]
        self.assertEqual(trend["kind"], "line")
        self.assertEqual(trend["values"], [5, 7])
        top, = self.ask("按地区汇总金额前2名", source_id=sid)["charts"]
        self.assertEqual(top["kind"], "bar")
        self.assertEqual(top["values"], [8, 3])
        self.client.delete("/api/sources/" + sid)
        self.assertEqual(self.client.get("/api/sessions/" + self.sid).json()["turns"][0]["charts"], [pie])

    def test_partial_unsafe_or_unusable_results_are_not_charted(self):
        rows = [{"dt": "a", "gmv": 3}, {"dt": "b", "gmv": 4}]
        result = {"status": "snapshot", "rows": rows}
        turn = {"results": [{"tool": "query_sql", "result": result}]}
        self.assertEqual(len(visuals.charts_for(turn)), 1)
        for extra in ({"mode": "clarification"}, {"analysis": {"status": "blocked"}}, {"input_error": "invalid"}):
            self.assertEqual(visuals.charts_for(turn | extra), [])
        for extra in ({"status": "unavailable"}, {"coverage": {"complete": False}},
                      {"rows": rows[:1]}, {"rows": rows + rows},
                      {"rows": rows + [{"dt": "c", "gmv": float("inf")}]}):
            self.assertEqual(visuals.charts_for({"results": [{"tool": "query_sql", "result": result | extra}]}), [])
        self.assertEqual(visuals.charts_for({"results": [{"tool": "get_churn_priority", "result": result}]}), [])

    def test_share_cannot_treat_a_limit_as_a_full_population(self):
        rows = [{"dimension": "a", "result": 4}, {"dimension": "b", "result": 3}]
        args = {"group_by": "地区", "metric": "金额", "aggregate": "sum", "limit": 2}
        item = {"tool": "query_source", "arguments": args,
                "result": {"status": "snapshot", "rows": rows, "verified_share": True}}
        self.assertEqual(visuals.charts_for({"results": [item]})[0]["kind"], "bar")
        args["limit"] = 50
        rows[0]["result"] = -1
        self.assertEqual(visuals.charts_for({"results": [item]}), [])
