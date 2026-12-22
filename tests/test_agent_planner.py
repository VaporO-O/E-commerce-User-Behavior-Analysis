"""Multi-step analyses use real snapshots, with simulated faults and provider proposals."""
from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from agent import app, dialogue, dynamic, planner, sources
from agent.api import create_app

QUESTION = "分析 11 月销售额增长的原因，并判断增长是否健康。"


def ask(question=QUESTION, context=None):
    return dialogue.respond(question, context or {}, app.deterministic_answer)


class GrowthTests(unittest.TestCase):
    @patch("agent.app.call_llm")
    def test_growth_replans_after_quality_findings(self, model):
        answer, ctx = ask()
        trace = answer["analysis"]
        self.assertEqual(trace["status"], "complete")
        self.assertEqual(ctx["comparison"], ["2019-10", "2019-11"])
        self.assertEqual([s["id"] for s in trace["steps"] if s["reason"]], ["flags", "sensitivity"])
        self.assertEqual(answer["tool_trace"], ["get_kpis", "query_sql", "get_data_quality", "query_sql"])
        for number in ("+550,021.38", "+23.80%", "+27.92%", "+3.60%", "2019-11-15", "2019-11-17", "人天"):
            self.assertIn(number, answer["answer"])
        self.assertIn("不能认定", answer["answer"])
        self.assertEqual(len(answer["evidence"]), 2)
        self.assertIn("purchase_events", answer["results"][-1]["result"]["sql"])
        model.assert_not_called()

    def test_normal_days_skip_extra_tools(self):
        response, _ = ask("分析10月15日GMV的变化原因")
        self.assertEqual(response["analysis"]["status"], "complete")
        self.assertFalse(any(s["reason"] for s in response["analysis"]["steps"]))
        self.assertIn("-2.10%", response["answer"])
        self.assertNotIn("剔除", response["answer"])

    def test_followups_reuse_a_verified_month(self):
        _, ctx = ask("11月 GMV 是多少")
        first, ctx = ask("增长健康吗？", ctx)
        self.assertIn("+23.80%", first["answer"])
        second, _ = ask("那剔除异常日后呢？", ctx)
        self.assertIn("+3.60%", second["answer"])

    def test_missing_baseline_does_not_replace_context(self):
        _, ctx = ask("11月17日GMV")
        answer, after = ask("分析10月销售额增长原因", ctx)
        self.assertEqual(after, ctx)
        self.assertEqual(answer["analysis"]["status"], "blocked")
        self.assertIn("2019-09", answer["answer"])
        self.assertNotIn("变化率", answer["answer"])
        self.assertFalse(any(s["status"] == "ok" for s in answer["analysis"]["steps"]))

    def test_zero_and_empty_sensitivity(self):
        response, _ = ask("分析11月16日GMV增长原因")
        self.assertIn("基期为 0", response["answer"])
        self.assertIn("没有剩余日期", response["answer"])

    def test_conflicting_totals_stop_before_quality(self):
        real = app.dispatch_tool
        def mismatch(tool, args):
            result = real(tool, args)
            if tool == "query_sql":
                result["rows"][0]["total_gmv"] += 1
            return result
        with patch("agent.app.dispatch_tool", side_effect=mismatch):
            answer, _ = ask()
        self.assertEqual(answer["analysis"]["status"], "blocked")
        self.assertNotIn("get_data_quality", answer["tool_trace"])
        self.assertNotIn("23.80%", answer["answer"])
        self.assertEqual(answer["analysis"]["repairs"], 0)

    def test_sql_repair_uses_another_checked_table(self):
        real = app.dispatch_tool
        def fail_daily(tool, args):
            if "FROM daily" in args.get("sql", ""):
                raise ValueError("test rejection")
            return real(tool, args)
        with patch("agent.app.dispatch_tool", side_effect=fail_daily):
            answer, _ = ask()
        self.assertEqual(answer["analysis"]["repairs"], 1)
        self.assertIn("FROM quality", answer["results"][1]["result"]["sql"])
        self.assertIn("+23.80%", answer["answer"])

    def test_cyclic_dependencies_are_bounded(self):
        jobs = [planner.Task("first", "first", "test", lambda _: 1, ("second",)),
                planner.Task("second", "second", "test", lambda _: 2, ("first",))]
        done, trace = planner.run(lambda: jobs)
        self.assertFalse(done)
        self.assertEqual(trace["status"], "blocked")

    def test_mismatched_versions_are_not_combined(self):
        real = app.dispatch_tool
        def different_version(tool, args):
            data = real(tool, args)
            if tool == "get_data_quality":
                data["snapshot"]["metric_version"] = "older"
            return data
        with patch("agent.app.dispatch_tool", side_effect=different_version):
            response, _ = ask()
        self.assertEqual(response["analysis"]["status"], "blocked")
        self.assertIn("版本不一致", response["answer"])

    def test_session_replays_trace_without_raw_rows_or_preview_write(self):
        with tempfile.TemporaryDirectory() as folder:
            with TestClient(create_app(Path(folder)/"history.db", app.deterministic_answer)) as client:
                sid = client.post("/api/sessions").json()["id"]
                body = {"session_id":sid, "question":QUESTION}
                self.assertEqual(client.post("/api/preview", json=body).json(), {})
                data = client.post("/api/ask", json=body).json()
                session = client.get("/api/sessions/"+sid).json()
                self.assertEqual(session["revision"], 1)
                saved = session["turns"][0]
                self.assertEqual(saved["analysis"], data["analysis"])
                self.assertNotIn("results", saved)
                self.assertEqual(len(saved["sql"]), 2)


def proposal(*plans):
    calls = [{"function":{"name":"aggregate","arguments":json.dumps(p)}} for p in plans]
    return {"choices":[{"message":{"tool_calls":calls}}]}


class SourceAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.plan = {"table":"test","group_by":"地区","metric":"金额","aggregate":"sum"}
        self.data = "日期,地区,金额\n2025-01-01,PrivateCity,10\n2025-01-02,B,20\n2025-02-01,C,45\n"

    def query(self, question, model=False, context=None):
        kind, tables, blob = sources.import_file("test.csv", self.data.encode())
        source = dict(kind=kind, tables=tables, data=blob, name="source", id="test", version="fixture", created="")
        return dynamic.respond(question, source, context or {}, use_model=model)

    def test_top_share_uses_full_filtered_denominator(self):
        result, ctx = self.query("按地区汇总金额前1名并计算占比")
        self.assertIn("60.00%", result["answer"])
        self.assertEqual(len(result["results"]), 2)
        self.assertNotIn("GROUP BY", result["results"][1]["result"]["sql"])
        self.assertIn("60.00%", self.query("那占比呢", context=ctx)[0]["answer"])
        filtered, _ = self.query("金额大于10的按地区汇总金额并计算占比")
        self.assertEqual(filtered["parameters"], [[10], [10]])
        self.assertIn("69.23%", filtered["answer"])

    def test_multiple_aggregates(self):
        result, _ = self.query("按地区汇总金额，同时统计记录数和平均值")
        self.assertEqual(len(result["results"]), 3)
        for text in ["记录数", "平均值", "合计"]:
            self.assertIn(text, result["answer"])

    def test_no_division_by_zero_or_missing_month(self):
        data, _ = self.query("按月汇总金额并分析环比")
        self.assertIn("+50.00%", data["answer"])
        self.data = self.data.replace("2025-02", "2025-03")
        self.assertIn("缺少上月数据", self.query("按月汇总金额并分析环比")[0]["answer"])
        self.data = "日期,地区,金额\n2025-01-01,A,0\n2025-02-01,B,45\n"
        self.assertIn("基期非正", self.query("按月汇总金额并分析环比")[0]["answer"])

    @patch.dict(os.environ, {"AGENT_LLM_URL":"http://localhost:10001"})
    @patch("agent.app.call_llm")
    def test_model_repair_only_sends_schema_and_sanitized_feedback(self, model):
        model.side_effect = [proposal(self.plan | {"metric":"SECRET_COLUMN"}), proposal(self.plan)]
        result, _ = self.query("把每个区域创造的收入列给我看", model=True)
        self.assertEqual(model.call_count, 2)
        self.assertEqual(result["analysis"]["repairs"], 1)
        self.assertEqual(result["analysis"]["status"], "complete")
        self.assertIn("PrivateCity", result["answer"])
        payload = str(model.call_args.args[2])
        self.assertIn("修正", payload)
        self.assertNotIn("SECRET_COLUMN", payload)
        self.assertNotIn("PrivateCity", payload)

    @patch.dict(os.environ, {"AGENT_LLM_URL":"http://localhost:10001"})
    @patch("agent.app.call_llm")
    def test_repeat_invalid_plan_stops_before_sql(self, model):
        model.return_value = proposal(self.plan | {"table":"missing"})
        with patch("agent.dynamic.execute") as execute:
            result, _ = self.query("整理一下地区营收数据", model=True)
            execute.assert_not_called()
        self.assertEqual(model.call_count, 2)
        self.assertEqual(result["analysis"]["status"], "blocked")

    @patch.dict(os.environ, {"AGENT_LLM_URL":"http://localhost:10001"})
    @patch("agent.app.call_llm")
    def test_one_model_round_for_two_distinct_goals(self, model):
        model.return_value = proposal(self.plan, self.plan | {"aggregate":"avg"})
        data, _ = self.query("按地区给出金额的总和与均值", model=True)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(len(data["results"]), 2)

    @patch("agent.app.call_llm")
    def test_no_provider_for_unresolved_question_without_opt_in(self, model):
        answer, _ = self.query("请按不存在的字段汇总金额并计算占比")
        self.assertEqual(answer["mode"], "clarification")
        model.assert_not_called()

    @patch.dict(os.environ, {"AGENT_LLM_URL":"http://localhost:10001"})
    @patch("agent.app.call_llm")
    def test_explicit_filter_must_survive_correction(self, model):
        filtered = self.plan | {"filters":[{"column":"金额","op":">","value":20}]}
        model.side_effect = [proposal(self.plan), proposal(filtered)]
        answer, _ = self.query("麻烦统计金额大于20的地区销售表现", model=True)
        self.assertEqual(answer["analysis"]["repairs"], 1)
        self.assertNotIn("PrivateCity", answer["answer"])
        self.assertIn("45", answer["answer"])

    @patch.dict(os.environ, {"AGENT_LLM_URL":"http://localhost:10001"})
    @patch("agent.app.call_llm", side_effect=TimeoutError("SENSITIVE"))
    def test_network_failure_not_retried_or_echoed(self, model):
        result, _ = self.query("按业务口径看营收表现", model=True)
        self.assertNotIn("SENSITIVE", str(result))
        self.assertEqual(model.call_count, 1)
        self.assertEqual(result["analysis"]["status"], "blocked")
