"""Use real business tools and a stub planner, without provider requests."""
import json
import os
import unittest
from unittest.mock import patch

from agent import app
from agent.briefs import preview
from agent.plan_cache import RecentPlans


def plan(*tools, presentation="report"):
    calls = []
    for i, tool in enumerate(tools):
        name, _, metric = tool.partition(":")
        args = {"presentation": presentation}
        if metric:
            args["metric"] = metric
        calls.append({"id": str(i), "type": "function",
                      "function": {"name": name, "arguments": json.dumps(args)}})
    return {"choices": [{"message": {"role": "assistant", "tool_calls": calls}}],
            "usage": {"total_tokens": 19}}


def reply(text):
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


@patch.dict(os.environ, {"AGENT_LLM_URL": "http://127.0.0.1:10001/v1/chat/completions"})
@patch("agent.app.call_llm")
class BriefTests(unittest.TestCase):
    def test_multi_round_decomposition_stops_after_formula_and_data(self, model):
        model.side_effect = [plan("get_kpis"), {"choices": [{"message": {"tool_calls": [
            {"id": "definition", "function": {"name": "get_metric_definition",
                                             "arguments": '{"metric":"gmv"}'}}]}}]}]
        r = app.llm_answer("GMV 的拆解里购买频次有什么意义？")
        self.assertEqual(model.call_count, 2)
        self.assertEqual(r["answer_source"], "tool_report")
        self.assertIn("14,481 个去重购买会话", r["answer"])
        self.assertIn("2.0407", r["answer"])

    def test_preview_has_real_sources_and_does_not_invoke_provider(self, model):
        r = preview("11 月 17 日 GMV 暴涨，能写成活动增长吗？")
        self.assertIn("546,957.47", r["answer"])
        self.assertIn("不能据此归因", r["answer"])
        self.assertTrue(r["evidence"])
        self.assertEqual(preview("上周利润率"), {})
        self.assertEqual(preview("给出 GMV 增长策略"), {})
        model.assert_not_called()

    def test_one_round_with_requested_evidence(self, model):
        model.return_value = plan("get_kpis", "get_data_quality")
        response = app.llm_answer("11月16日成交额异常，能归因活动吗？")
        self.assertEqual(model.call_count, 1)
        self.assertEqual(response["answer_source"], "tool_report")
        self.assertEqual(response["tokens"], 19)
        self.assertIn("228,894.47", response["answer"])
        self.assertIn("不能据此归因", response["answer"])
        self.assertEqual(len(response["evidence"]), 2)
        self.assertEqual([s["node"] for s in response["workflow"]],
                         ["plan", "tool", "tool", "render", "verify"])

    def test_no_evidence_no_shortcut(self, model):
        model.side_effect = [plan("get_kpis"), reply("确定是活动增长")]
        r = app.llm_answer("11月17日 GMV 异常，能归因活动吗？")
        self.assertEqual(r["fallback_reason"], "no_evidence")
        self.assertNotIn("确定是活动增长", r["answer"])

    def test_unavailable_outside_snapshot_only(self, model):
        model.return_value = plan("get_kpis")
        r = app.llm_answer("2024-06-01 GMV 多少？")
        self.assertEqual(model.call_count, 1)
        self.assertIn("不可用", r["answer"])
        self.assertNotIn("5,172,468", r["answer"])
        self.assertEqual(r["results"][0]["result"]["status"], "unavailable")

    def test_review_is_preserved_when_requested(self, model):
        model.side_effect = [plan("get_data_quality", presentation="analysis"),
                             reply("当前证据无法确定是订单补录，仍待复核。")]
        r = app.llm_answer("11月17日数据异常，能确定是订单补录吗？")
        self.assertEqual(model.call_count, 2)
        self.assertEqual(r["answer_source"], "model_text")
        self.assertNotIn("presentation", r["results"][0]["arguments"])

    def test_unsupported_causal_claim_rejected(self, model):
        model.side_effect = [plan("get_data_quality", presentation="analysis"),
                             reply("虽然未核查，但确定是订单补录。")]
        r = app.llm_answer("11月17日数据异常，能确定是订单补录吗？")
        self.assertEqual(r["fallback_reason"], "unsupported_attribution")

    def test_stale_buyer_count_does_not_replace_published_value(self, model):
        model.return_value = plan("get_funnel")
        r = app.llm_answer("为什么漏斗购买人数是 4,800 和 7,096？")
        self.assertIn("不完全一致", r["answer"])
        self.assertIn("5,493", r["answer"])
        self.assertNotIn("4,800", r["answer"])

    def test_invalid_presentation_rejected(self, model):
        model.return_value = plan("get_kpis", presentation="untrusted")
        self.assertEqual(app.llm_answer("GMV 多少？")["fallback_reason"], "invalid_tool_arguments")

    def test_exact_repeat_reexecutes_tools_and_does_not_cache_answers(self, model):
        model.return_value = plan("get_kpis")
        cache = RecentPlans()
        question = "11月17日GMV多少？"
        first = cache.answer(question)
        first["results"][0]["result"]["gmv"] = 0
        with patch("agent.app.dispatch_tool", wraps=app.dispatch_tool) as dispatch:
            repeated = cache.answer(question)
            self.assertEqual(dispatch.call_count, 1)
        self.assertEqual(repeated["mode"], "cached_plan")
        self.assertEqual(repeated["tokens"], 0)
        self.assertIn("546,957.47", repeated["answer"])
        self.assertEqual(model.call_count, 1)
        cache.answer("11月15日GMV多少？")
        self.assertEqual(model.call_count, 2)

    def test_expired_plan_and_network_fallback_are_not_cached(self, model):
        model.side_effect = [TimeoutError(), plan("get_kpis"), plan("get_kpis")]
        cache = RecentPlans(ttl=0)
        statuses = [cache.answer("全期 GMV 多少？")["mode"] for _ in range(3)]
        self.assertEqual(statuses, ["deterministic", "llm", "llm"])
        self.assertEqual(model.call_count, 3)

    def test_no_reuse_when_the_snapshot_is_no_longer_valid(self, model):
        model.side_effect = [plan("get_kpis"), TimeoutError()]
        cache = RecentPlans()
        cache.answer("全期 GMV 多少？")
        with patch("agent.app.read_manifest", return_value={"status": "synthetic_fixture"}):
            stale = cache.answer("全期 GMV 多少？")
        self.assertEqual(stale["mode"], "deterministic")
        self.assertNotIn("5,172,468.08", stale["answer"])
        self.assertEqual(model.call_count, 2)
