"""HTTP and dialogue regression tests against the local snapshot, with no provider calls."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from agent import app
from agent.api import create_app
from agent.plan_cache import RecentPlans
from evals.business import evaluate_case, evaluate_sql, load_cases, sql_cases


class ChatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "chat.sqlite3"
        self.answer = Mock(side_effect=app.deterministic_answer)
        self.client = TestClient(create_app(self.path, self.answer))
        self.sid = self.client.post("/api/sessions").json()["id"]

    def post(self, question, **options):
        return self.client.post("/api/ask", json={"question": question, "session_id": self.sid, **options})

    def ask(self, question):
        response = self.post(question)
        self.assertEqual(response.status_code, 200, response.text[:200])
        return response.json()

    def state(self):
        return self.client.get("/api/sessions/" + self.sid).json()

    def test_legacy_dashboard_and_evidence(self):
        self.assertTrue(self.client.get("/api/health").json()["ok"])
        self.assertEqual(self.client.get("/api/dashboard").status_code, 200)
        self.assertIn("chat.js", self.client.get("/").text)
        self.assertEqual(self.client.get("/chat.js").status_code, 200)
        self.assertEqual(self.client.get("/evidence/.env").status_code, 404)
        self.assertEqual(self.client.get("/evidence/agent/app.py").status_code, 404)
        data = self.client.post("/api/ask", json={"question": "11月17日 GMV"}).json()
        self.assertNotIn("session_id", data)
        self.assertEqual(self.client.get("/evidence/" + data["evidence"][0]["path"]).status_code, 200)
        self.assertEqual(self.state()["turns"], [])

    def test_reject_invalid_input(self):
        for payload in ({"question": 1}, {"question": " "}, {"question": "a" * 4001},
                        {"question": "查" * 6000}, {"question": "GMV", "prompt": "fake"},
                        {"question": "GMV", "revision": 2}):
            self.assertEqual(self.client.post("/api/ask", json=payload).status_code, 400)
        self.answer.assert_not_called()

    def test_date_followup_and_zero_base(self):
        first = self.ask("11月17日 GMV 暴涨，能写成活动增长吗？")
        self.assertIn("get_data_quality", first["tool_trace"])
        second = self.ask("那前一天呢？")
        self.assertIn("228,894.47", second["answer"])
        self.assertEqual(second["query"], {"date": "2019-11-16"})
        third = self.ask("和 15 号比增长了多少？")
        self.assertIn("基期为 0", third["answer"])
        self.assertEqual(third["tool_trace"], ["query_sql", "get_data_quality"])
        self.assertIn("370.98", self.ask("那客单价呢？")["answer"])

    def test_compare_does_not_reverse_dates(self):
        self.ask("11月17日 GMV")
        result = self.ask("和 16 号比呢？")
        self.assertIn("+318,063.00", result["answer"])
        self.assertIn("+138.96%", result["answer"])
        self.assertIn("2019-11-17", self.ask("为什么？")["resolved_question"])

    def test_ask_for_comparison_base(self):
        self.ask("11月17日 GMV")
        options = self.ask("增长了多少？")
        self.assertEqual(options["mode"], "clarification")
        self.assertIn("+318,063.00", self.ask("16号")["answer"])
        self.assertIn("+318,063.00", self.ask("11月17日 GMV 比前一天增长多少？")["answer"])

    def test_explicit_comparison_needs_a_base(self):
        choices = self.ask("11月17日 GMV 增长了多少？")["choices"]
        self.assertIn("+318,063.00", self.ask(choices[0])["answer"])

    def test_local_lookups_do_not_replace_unknown_topics(self):
        self.ask("11月17日 GMV 是多少？")
        self.ask("那前一天呢？")
        self.assertIn("492", self.ask("购买用户数呢？")["answer"])
        self.answer.assert_not_called()
        self.ask("那11月17日的仓储周转呢？")
        self.answer.assert_called_once_with("那11月17日的仓储周转呢？")

    def test_existing_business_and_sql_cases_through_session_api(self):
        for cases, evaluate in [(load_cases(), evaluate_case), (sql_cases(), evaluate_sql)]:
            for case in cases:
                question = case["question"] if isinstance(case, dict) else case[1]
                with self.subTest(question=question):
                    self.sid = self.client.post("/api/sessions").json()["id"]
                    result = evaluate(case, self.ask(question), mode="deterministic")
                    self.assertEqual(result["status"], "pass")

    def test_rank_month_and_limit(self):
        self.ask("10 月 GMV 最高的前 3 天是哪几天？")
        changed = self.ask("把刚才的结果改成11月")
        rows = changed["results"][0]["result"]["rows"]
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["dt"].startswith("2019-11") for r in rows))
        self.assertEqual(len(self.ask("换成前5")["results"][0]["result"]["rows"]), 5)
        self.assertIn("LIMIT 5", self.state()["turns"][-1]["sql"][0])

    def test_clarification_survives_restart(self):
        first = self.ask("转化率是多少？")
        self.assertEqual(first["mode"], "clarification")
        self.assertEqual(first["tool_trace"], [])
        self.assertEqual(first["evidence"], [])
        self.answer.assert_not_called()
        self.client = TestClient(create_app(self.path, self.answer), cookies=dict(self.client.cookies))
        self.assertEqual(self.state()["turns"][0]["choices"], first["choices"])
        resolved = self.ask("第1个")
        self.assertIn("10.31%", resolved["answer"])
        self.assertNotIn("pending", resolved["context"])
        self.assertEqual(resolved["tool_trace"], ["get_funnel"])

    def test_daily_rate_is_not_strict_funnel(self):
        options = self.ask("11月17日的转化率呢？")
        result = self.ask(options["choices"][0])
        self.assertIn("23.01%", result["answer"])
        self.assertIn("无序", result["answer"])
        self.assertEqual(result["tool_trace"], ["get_kpis"])
        self.ask("那转化率呢？")
        self.assertIn("22.95%", self.ask("付费用户率")["answer"])

    def test_date_and_metric_can_be_supplied_separately(self):
        self.assertEqual(self.ask("11月17日")["mode"], "clarification")
        self.assertIn("546,957.47", self.ask("GMV")["answer"])
        self.assertEqual(self.ask("昨天的客单价呢？")["mode"], "clarification")
        self.assertIn("370.98", self.ask("11月16日")["answer"])

    def test_unavailable_and_new_topic(self):
        original = self.ask("11月17日 GMV")["context"]
        self.assertEqual(self.ask("2020-11-03 GMV")["context"], original)
        self.assertEqual(self.ask("退款率")["context"], original)
        self.ask("转化率是多少？")
        result = self.ask("RFM 用户分层")
        self.assertEqual(result["query"], {})
        self.assertNotIn("pending", result["context"])
        self.assertEqual(self.ask("那前一天呢？")["mode"], "clarification")

    def test_preview_does_not_consume_turn(self):
        self.ask("11月17日 GMV")
        before = self.state()
        self.answer.reset_mock()
        response = self.client.post("/api/preview", json={"session_id": self.sid, "question": "前一天呢？"})
        self.assertIn("228,894.47", response.json()["answer"])
        self.assertEqual(self.state(), before)
        self.answer.assert_not_called()

    def test_isolation_and_deletion(self):
        self.ask("11月17日 GMV")
        other = self.client.post("/api/sessions").json()["id"]
        self.assertEqual(self.post("那前一天呢？", session_id=other).json()["mode"], "clarification")
        path = "/api/sessions/" + self.sid
        outsider = TestClient(create_app(self.path, self.answer))
        self.assertEqual(outsider.get("/api/sessions").json(), [])
        self.assertEqual(outsider.get(path).status_code, 404)
        self.assertEqual(outsider.delete(path).status_code, 404)
        self.assertEqual(outsider.post("/api/ask", json={"session_id": self.sid, "question": "GMV"}).status_code, 404)
        self.assertEqual(self.client.delete(path).status_code, 204)
        self.assertEqual(self.post("GMV").status_code, 404)
        self.assertEqual(len(self.client.get("/api/sessions").json()), 1)

    def test_optimistic_concurrency(self):
        barrier = threading.Barrier(2, timeout=10)
        def simultaneous(question):
            barrier.wait()
            return app.deterministic_answer(question)
        self.answer.side_effect = simultaneous
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(self.post, ["RFM 分层", "GMV 如何拆解？"]))
        self.assertEqual(sorted(r.status_code for r in results), [200, 409])
        self.assertEqual(len(self.state()["turns"]), 1)
        self.assertEqual(self.post("GMV", revision=0).status_code, 409)

    def test_raw_samples_and_provider_details_are_not_saved(self):
        self.assertTrue(self.ask("流失名单")["results"][0]["result"]["sample"])
        self.assertNotIn("results", self.state()["turns"][0])
        self.assertNotIn("sample", self.state()["turns"][0])

    @patch.dict(os.environ, {"AGENT_LLM_URL": "http://127.0.0.1:10001/v1/chat/completions"})
    @patch("agent.app.call_llm")
    def test_mocked_langgraph_investigation_uses_only_current_scope(self, model):
        model.return_value = {"choices": [{"message": {"role": "assistant", "tool_calls": [
            {"id": str(i), "type": "function", "function": {
                "name": name, "arguments": '{"presentation":"report"}'}}
            for i, name in enumerate(("get_kpis", "get_data_quality"))
        ]}}]}
        self.ask("11月17日 GMV 多少？隐私标记")
        self.answer.side_effect = RecentPlans().answer
        result = self.ask("为什么？")
        self.assertEqual(result["mode"], "llm")
        self.assertEqual(result["query"], {"date": "2019-11-17"})
        self.assertNotIn("隐私标记", str(model.call_args))
        self.assertIn("get_data_quality", result["tool_trace"])
