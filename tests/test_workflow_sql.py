import os
import unittest
from unittest.mock import patch

from agent import app
from agent.queries import validated_sql
from evals.business import evaluate_sql, sql_cases


def completion(text=None, sql=None):
    import json
    message = {"role": "assistant", "content": text}
    if sql:
        message["tool_calls"] = [{"id": "call", "type": "function", "function": {
            "name": "query_sql", "arguments": json.dumps({"sql": sql})}}]
    return {"choices": [{"message": message}], "usage": {"total_tokens": 20}}


class QueryTests(unittest.TestCase):
    def test_rank_comparison_and_monthly_aggregation(self):
        top = app.deterministic_answer("10月GMV最高的前3天")
        self.assertEqual(top["tool_trace"], ["query_sql"])
        self.assertEqual(top["results"][0]["result"]["rows"][0]["dt"], "2019-10-16")
        comparison = app.deterministic_answer("对比11月15日和11月17日的 GMV，分别是多少？")
        self.assertEqual([row["gmv"] for row in comparison["results"][0]["result"]["rows"]], [0, 546957.47])
        monthly = app.deterministic_answer("按月汇总GMV")
        rows = monthly["results"][0]["result"]["rows"]
        self.assertEqual([row["total_gmv"] for row in rows], [2311223.35, 2861244.73])

    def test_unknown_requests_are_not_reported_as_overall_kpis(self):
        for q in ["上周GMV多少", "11月17日的退款率是多少", "那前一天呢", "你好", "11月GMV同比", "哪些天 GMV 高于 10000"]:
            self.assertEqual(app.deterministic_answer(q)["tool_trace"], [])

    def test_zero_amount_must_be_explicit_and_bound_to_the_correct_day(self):
        case = sql_cases()[2]
        result = app.deterministic_answer("对比11月15日和17日的GMV")
        self.assertEqual(evaluate_sql(case, result, mode="deterministic")["status"], "pass")
        result["answer"] = result["answer"].replace("GMV 0", "GMV 100")
        self.assertEqual(evaluate_sql(case, result, mode="deterministic")["status"], "fail")

    def test_read_only_sql_boundary(self):
        for sql in ("DELETE FROM daily", "SELECT * FROM daily", "SELECT gmv FROM daily; SELECT dt FROM daily",
                    "SELECT gmv FROM daily LIMIT 99", "SELECT name FROM sqlite_master",
                    "SELECT user_id FROM churn_high_risk_users", "SELECT SUM(dau) FROM daily",
                    "SELECT randomblob(1000), dt FROM daily", "SELECT 1 FROM daily",
                    "SELECT dt FROM daily JOIN quality USING(dt)", "SELECT gmv FROM daily WHERE dt IN (SELECT dt FROM daily)"):
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                validated_sql(sql)
        self.assertEqual(len(app.query_sql("SELECT dt FROM daily")["rows"]), 50)

    @patch.dict(os.environ, {"AGENT_LLM_URL": "http://127.0.0.1:10001/v1/chat/completions"})
    @patch("agent.app.call_llm")
    def test_sql_repair_and_grounded_rendering(self, provider):
        provider.side_effect = [completion(sql="SELECT missing FROM daily"),
                                completion(sql="SELECT dt, gmv FROM daily ORDER BY gmv DESC LIMIT 1")]
        answer = app.llm_answer("GMV最高的是哪一天？")
        self.assertEqual(answer["mode"], "llm")
        self.assertEqual(answer["workflow"][1]["status"], "rejected")
        self.assertIn("546,957.47", answer["answer"])
        self.assertEqual(provider.call_count, 2)
        self.assertEqual(answer["tokens"], 40)

    @patch.dict(os.environ, {"AGENT_LLM_URL": "http://127.0.0.1:10001/v1/chat/completions"})
    @patch("agent.app.call_llm")
    def test_projection_preserves_rank_and_requires_the_requested_column(self, provider):
        provider.side_effect = [
            completion(sql="SELECT brand, view_users FROM brands ORDER BY purchase_users DESC LIMIT 3"),
            completion(sql="SELECT brand, purchase_users FROM brands ORDER BY purchase_users ASC LIMIT 3"),
            completion(sql="SELECT brand, view_users, purchase_users FROM brands ORDER BY purchase_users DESC LIMIT 3")]
        case = sql_cases()[3]
        result = app.llm_answer(case[1])
        self.assertEqual(provider.call_count, 3)
        self.assertEqual(evaluate_sql(case, result, mode="llm")["status"], "pass")
        self.assertIn("view_users", result["results"][0]["result"]["sql"])
        self.assertNotIn("view_users", result["results"][0]["result"]["rows"][0])

    @patch.dict(os.environ, {"AGENT_LLM_URL": "http://127.0.0.1:10001/v1/chat/completions"})
    @patch("agent.app.call_llm")
    def test_incorrect_kpi_text_causes_fallback(self, provider):
        call = completion(sql="unused")
        call["choices"][0]["message"]["tool_calls"][0]["function"] = {"name": "get_kpis", "arguments": "{}"}
        provider.side_effect = [call, completion("GMV 是 123 元")]
        result = app.llm_answer("全期 GMV 是多少？")
        self.assertEqual(result["fallback_reason"], "unverified_numbers")
        self.assertIn("5,172,468.08", result["answer"])

    @patch.dict(os.environ, {"AGENT_LLM_URL": "http://127.0.0.1:10001/v1/chat/completions"})
    @patch("agent.app.call_llm")
    def test_conflicting_conclusions_rejected_despite_valid_tool(self, provider):
        for question, name, answer in [
            ("漏斗分母可以混用吗？", "get_funnel", "严格漏斗和无序总览可以混用分母，但不能混用。"),
            ("11月15日数据质量异常吗？", "get_data_quality", "零成交：无。异常待复核。"),
            ("11月17日数据质量如何？", "get_data_quality", "此日不在数据范围内。")]:
            call = completion(sql="unused")
            call["choices"][0]["message"]["tool_calls"][0]["function"] = {"name": name, "arguments": "{}"}
            provider.side_effect = [call, completion(answer)]
            result = app.llm_answer(question)
            self.assertEqual(result["fallback_reason"], "conflicting_evidence")
