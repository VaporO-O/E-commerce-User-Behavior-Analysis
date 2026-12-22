"""Offline checks across retrieval, SQL binding, planning and history."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from agent import app, catalog, dialogue, knowledge, queries
from agent.api import create_app
from scripts.evaluate_knowledge import evaluate


class RetrievalTests(unittest.TestCase):
    def test_index_is_traceable_and_does_not_scan_runtime(self):
        corpus = knowledge.index()
        self.assertEqual(len(corpus.entries), len({x["id"] for x in corpus.entries}))
        for item in corpus.entries:
            with self.subTest(item=item["id"]):
                file = (app.ROOT / item["source"]).resolve()
                self.assertTrue(file.is_file() and app.evidence_allowed(file))
                source = file.relative_to(app.ROOT.resolve())
                self.assertNotIn("tmp", source.parts)
                self.assertNotIn(".env", str(source))
        self.assertEqual(corpus.version, knowledge.Index(knowledge.documents()).version)

    def test_metric_aliases_resolve_to_tool_catalog(self):
        for key, spec in catalog.METRICS.items():
            self.assertIn(spec["tool"], app.TOOLS)
            self.assertTrue(set(spec["scope"]) <= {"day", "range", "full"})
            for name in [spec["name"], *spec["aliases"]]:
                self.assertEqual(app.get_metric_definition(name)["metric"], key, name)

    def test_retrieval_regression(self):
        report = evaluate()
        self.assertGreaterEqual(report["macro_recall@3"], .9)
        self.assertEqual(report["abstained"], report["negatives"])
        self.assertEqual(knowledge.index().search("    "), [])

    def test_all_example_pairs_execute_and_match_reference(self):
        for key, item in catalog.EXAMPLES.items():
            with self.subTest(example=key):
                question = item["title"]
                dates = app.extract_date_args(question)
                self.assertEqual(queries.example_id(question, dates), key)
                reference = app.query_sql(item["sql"], **dates)
                self.assertEqual(reference["status"], "snapshot")
                self.assertTrue(reference["rows"])
                answer, _ = dialogue.respond(question, {}, app.deterministic_answer)
                self.assertEqual(answer["tool_trace"], ["query_sql"])
                self.assertEqual(answer["results"][0]["result"]["rows"], reference["rows"])
                self.assertEqual(answer["knowledge"]["items"][0]["id"], key)

    def test_reference_example_never_overrides_requested_dates(self):
        question = "对比 11 月 12 日和 11 月 13 日 GMV，分别是多少？"
        result, _ = dialogue.respond(question, {}, app.deterministic_answer)
        item = result["knowledge"]["items"][0]
        self.assertEqual(item["id"], "compare")
        self.assertIn("2019-11-15", item["sql"])
        sql = result["results"][0]["result"]["sql"]
        self.assertNotIn("2019-11-15", sql)
        self.assertEqual([r["dt"] for r in result["results"][0]["result"]["rows"]],
                         ["2019-11-12", "2019-11-13"])

    def test_bounded_context_does_not_include_question_as_instruction(self):
        raw = "GMV 最高的前5天，附加标记 DO_NOT_COPY"
        hits = knowledge.retrieve(raw, "gmv_top")
        prompt = knowledge.prompt_context(hits, budget=260)
        self.assertIn("ORDER BY gmv DESC", prompt)
        self.assertNotIn("DO_NOT_COPY", prompt)
        self.assertLessEqual(len(hits["items"]), 4)
        self.assertEqual(knowledge.prompt_context(hits, budget=5), "")
        self.assertEqual(knowledge.prompt_context(knowledge.retrieve("仓库面积多大")), "")

    @patch.dict(os.environ, {"AGENT_LLM_URL": "http://127.0.0.1:10001/v1/chat/completions"})
    @patch("agent.app.call_llm")
    def test_model_gets_relevant_sql_example_but_must_call_tool(self, provider):
        provider.return_value = {"choices": [{"message": {"content": "成交总额是 100 万。"}}]}
        result = app.llm_answer("10月 GMV 最高的前2天是哪几天？")
        system = provider.call_args.args[2]["messages"][0]["content"]
        self.assertIn("[sql/gmv_top]", system)
        self.assertIn("LIMIT 3", system)
        self.assertNotIn("[sql/brand", system)
        self.assertIn("fallback_reason", result)
        self.assertNotIn("100 万", result["answer"])
        self.assertEqual(len(result["results"][0]["result"]["rows"]), 2)

    @patch.dict(os.environ, {"AGENT_LLM_URL": "http://127.0.0.1:10001/v1/chat/completions"})
    @patch("agent.app.call_llm")
    def test_model_gets_quality_notes_and_metric_definition(self, provider):
        provider.return_value = {"choices": [{"message": {"content": "增长了"}}]}
        app.llm_answer("11月17日 GMV 暴涨，能写成活动增长吗？")
        prompt = provider.call_args.args[2]["messages"][0]["content"]
        self.assertIn("[document/quality]", prompt)
        self.assertIn("[metric/gmv]", prompt)
        self.assertNotIn("churn_high_risk_users", prompt)

    def test_cannot_use_an_example_to_bypass_sql_guard(self):
        with patch.dict(catalog.EXAMPLES, {"gmv_top": {"sql": "SELECT * FROM daily LIMIT 3"}}):
            result = app.deterministic_answer("GMV 最高的前3天")
            self.assertEqual(result["results"][0]["result"]["status"], "unavailable")


class KnowledgeAPITests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.client = TestClient(create_app(Path(tmp.name) / "db.sqlite3", app.deterministic_answer))
        self.sid = self.client.post("/api/sessions").json()["id"]

    def ask(self, question):
        res = self.client.post("/api/ask", json={"question": question, "session_id": self.sid})
        self.assertEqual(res.status_code, 200)
        return res.json()

    def test_search_filter_and_readonly(self):
        data = self.client.get("/api/knowledge", params={"q":"成交额排行","kind":"sql","limit":1}).json()
        self.assertEqual(data["items"][0]["id"], "gmv_top")
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["counts"]["sql"], len(catalog.EXAMPLES))
        self.assertEqual(self.client.get("/api/knowledge?kind=private").status_code, 400)
        self.assertEqual(self.client.get("/api/knowledge?limit=500").status_code, 400)
        self.assertEqual(self.client.get("/api/sessions/" + self.sid).json()["turns"], [])
        self.assertEqual(self.client.get("/evidence/agent/catalog/examples.json").status_code, 200)
        self.assertEqual(self.client.get("/evidence/agent/catalog/__init__.py").status_code, 404)

    def test_glossary_clarification_and_history(self):
        turn = self.ask("高净值客户有多少？")
        self.assertEqual(turn["mode"], "clarification")
        self.assertEqual(turn["results"], [])
        self.assertEqual(turn["knowledge"]["items"][0]["id"], "valuable")
        answer = self.ask("第1个")
        self.assertIn("993", answer["answer"])
        self.assertEqual(answer["tool_trace"], ["get_rfm"])
        stored = self.client.get("/api/sessions/" + self.sid).json()["turns"]
        self.assertEqual(stored[0]["knowledge"], turn["knowledge"])
        self.assertNotIn("results", stored[1])

    def test_no_substitution_for_missing_cohorts(self):
        for q in ("沉睡用户有多少？", "老客占比", "跑掉的用户有多少"):
            result = self.ask(q)
            self.assertEqual(result["mode"], "clarification")
            self.assertEqual(result["evidence"], [])
        self.assertEqual(self.ask("查看流失标签定义")["mode"], "knowledge")

    def test_overview_and_metric_aliases_keep_date(self):
        result = self.ask("11月17日大盘怎么样")
        self.assertIn("4,980", result["answer"])
        self.assertIn("546,957.47", result["answer"])
        self.assertIn("228,894.47", self.ask("前一天呢？")["answer"])
        self.assertIn("370.98", self.ask("那每单均价呢？")["answer"])
        self.assertIn("492", self.ask("那买家数呢？")["answer"])

    def test_compare_definitions(self):
        result = self.ask("客单价和 ARPPU 有什么区别？")
        self.assertIn("user_session", result["answer"])
        self.assertIn("去重购买用户", result["answer"])
        self.assertEqual({x["result"]["metric"] for x in result["results"]}, {"arppu", "aov"})

    def test_document_answer_is_cited_without_live_measurement(self):
        data = self.client.post("/api/ask", json={"question":"A/B 实验的护栏指标是什么？"}).json()
        self.assertEqual(data["mode"], "knowledge")
        self.assertEqual(data["tool_trace"], [])
        self.assertIn("人均 GMV", data["answer"])
        self.assertIn("lines", data["knowledge"]["items"][0])
        self.assertEqual(data["evidence"][0]["path"], "ab_test/ab_test_design.md")

    def test_metric_scope_rejects_range_sum(self):
        result = self.ask("11月买家数")
        self.assertIn("不可用", result["answer"])
        self.assertEqual(result["input_error"], "unavailable_metric")
        self.assertNotIn("7,096", result["answer"])
