"""Mocked provider protocol tests. Passing these is NOT model-quality evidence."""
import os
import unittest
from unittest.mock import patch

from agent.app import llm_answer


def reply(content=None, calls=None):
    message = {}
    if content is not None:
        message["content"] = content
    if calls is not None:
        message["tool_calls"] = calls
    return {"choices": [{"message": message}]}


def tool_call(name="get_funnel", arguments="{}", call_id="fixture-call-1"):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


@patch.dict(os.environ, {"AGENT_LLM_URL": "https://provider.invalid/chat/completions", "AGENT_API_KEY": "fixture-secret"})
class LLMProtocolTests(unittest.TestCase):
    question = "严格漏斗各阶段人数是多少？"

    def assert_safe_fallback(self, result):
        self.assertEqual(result["mode"], "deterministic")
        self.assertTrue(result.get("fallback_reason"))
        self.assertTrue(result.get("tool_trace"))
        self.assertTrue(result.get("evidence"))
        self.assertNotIn("完全没有证据的数字 999999999", result["answer"])
        self.assertNotIn("fixture-secret", str(result))

    @patch("agent.app.call_llm")
    def test_no_tool_call_cannot_return_unsupported_model_text(self, provider):
        provider.return_value = reply("完全没有证据的数字 999999999")
        result = llm_answer(self.question)
        self.assert_safe_fallback(result)
        self.assertEqual(result["fallback_reason"], "no_tool_calls")

    @patch("agent.app.call_llm")
    def test_malformed_json_arguments_fall_back(self, provider):
        provider.return_value = reply(calls=[tool_call(arguments="{bad json")])
        self.assert_safe_fallback(llm_answer(self.question))

    @patch("agent.app.call_llm")
    def test_array_arguments_fall_back(self, provider):
        provider.return_value = reply(calls=[tool_call(arguments="[]")])
        self.assert_safe_fallback(llm_answer(self.question))

    @patch("agent.app.call_llm")
    def test_unknown_parameter_is_rejected(self, provider):
        provider.return_value = reply(calls=[tool_call(arguments='{"arbitrary_sql":"DROP TABLE user_behavior_clean"}')])
        self.assert_safe_fallback(llm_answer(self.question))

    @patch("agent.app.call_llm")
    def test_unknown_tool_is_rejected(self, provider):
        provider.return_value = reply(calls=[tool_call(name="execute_sql")])
        self.assert_safe_fallback(llm_answer(self.question))

    @patch("agent.app.call_llm")
    def test_invalid_metric_type_is_rejected(self, provider):
        provider.return_value = reply(calls=[tool_call(name="get_metric_definition", arguments='{"metric":["aov"]}')])
        self.assert_safe_fallback(llm_answer(self.question))

    @patch("agent.app.call_llm")
    def test_invalid_calendar_date_is_rejected(self, provider):
        provider.return_value = reply(calls=[tool_call(name="get_kpis", arguments='{"date":"2019-02-30"}')])
        self.assert_safe_fallback(llm_answer(self.question))

    @patch("agent.app.call_llm")
    def test_null_date_cannot_silently_become_full_period(self, provider):
        provider.return_value = reply(calls=[tool_call(name="get_kpis", arguments='{"date":null}')])
        self.assert_safe_fallback(llm_answer(self.question))

    @patch("agent.app.call_llm")
    def test_unrelated_tool_cannot_support_anomaly_conclusion(self, provider):
        provider.side_effect = [reply(calls=[tool_call(name="get_metric_definition", arguments='{"metric":"gmv"}')]),
                                reply("完全没有证据的数字 999999999")]
        result = llm_answer("11 月 17 日 GMV 暴涨，能写成活动增长吗？")
        self.assertEqual(result["mode"], "deterministic")
        self.assertEqual(result["fallback_reason"], "no_evidence")
        self.assertIn("get_data_quality", result["tool_trace"])
        self.assertNotIn("完全没有证据的数字 999999999", result["answer"])

    @patch("agent.app.call_llm")
    def test_metric_definition_cannot_support_requested_daily_values(self, provider):
        provider.side_effect = [reply(calls=[tool_call(name="get_metric_definition", arguments='{"metric":"aov"}')]),
                                reply("GMV 是 999999999，AOV 是 888888888。")]
        result = llm_answer("2019-11-17 GMV和AOV是多少？")
        self.assertEqual(result["mode"], "deterministic")
        self.assertEqual(result["fallback_reason"], "no_evidence")
        self.assertIn("get_kpis", result["tool_trace"])
        self.assertEqual(result["query"]["date"], "2019-11-17")
        self.assertNotIn("999999999", result["answer"])
        self.assertNotIn("888888888", result["answer"])

    @patch("agent.app.call_llm")
    def test_definition_cannot_satisfy_mixed_formula_and_value_question(self, provider):
        provider.side_effect = [reply(calls=[tool_call(name="get_metric_definition", arguments='{"metric":"gmv"}')]),
                                reply("GMV公式是购买金额之和，当日数值是 999999999。")]
        result = llm_answer("2019-11-17 GMV公式是什么，当日数值是多少？")
        self.assertEqual(result["mode"], "deterministic")
        self.assertEqual(result["fallback_reason"], "no_evidence")
        self.assertIn("get_kpis", result["tool_trace"])
        self.assertNotIn("999999999", result["answer"])

    @patch("agent.app.call_llm")
    def test_definition_is_sufficient_for_pure_formula_question(self, provider):
        provider.side_effect = [reply(calls=[tool_call(name="get_metric_definition", arguments='{"metric":"gmv"}')]),
                                reply("GMV 的公式是所有 purchase 事件的 price 之和。")]
        result = llm_answer("GMV公式是什么？")
        self.assertEqual(result["mode"], "llm")
        self.assertEqual(result["tool_trace"], ["get_metric_definition"])
        self.assertTrue(result["evidence"])
        self.assertEqual(provider.call_count, 2)

    @patch("agent.app.call_llm")
    def test_network_failure_uses_local_evidence(self, provider):
        provider.side_effect = TimeoutError("provider timed out")
        result = llm_answer(self.question)
        self.assert_safe_fallback(result)
        self.assertEqual(result["fallback_reason"], "llm_error")

    @patch("agent.app.call_llm")
    def test_malformed_provider_response_uses_local_evidence(self, provider):
        provider.return_value = {"choices": []}
        self.assert_safe_fallback(llm_answer(self.question))

    @patch("agent.app.dispatch_tool")
    @patch("agent.app.call_llm")
    def test_tool_without_evidence_cannot_authorize_model_answer(self, provider, dispatch):
        provider.side_effect = [reply(calls=[tool_call()]), reply("完全没有证据的数字 999999999")]
        # Only the LLM dispatch is mocked. The deterministic fallback must still
        # read the real local source; preserve it for subsequent invocations.
        from agent import app
        original = app.TOOLS["get_funnel"]
        calls = 0

        def fake_dispatch(name, args):
            nonlocal calls
            calls += 1
            if calls == 1:
                return {"status": "snapshot", "strict_funnel": [], "evidence": []}
            return original(args)

        dispatch.side_effect = fake_dispatch
        result = llm_answer(self.question)
        self.assert_safe_fallback(result)
        self.assertEqual(result["fallback_reason"], "no_evidence")

    @patch("agent.app.call_llm")
    def test_tool_output_is_sent_to_next_provider_turn(self, provider):
        provider.side_effect = [reply(calls=[tool_call()]), reply("严格漏斗与无序总览的分母不同。")]
        result = llm_answer(self.question)
        self.assertEqual(result["mode"], "llm")
        self.assertEqual(result["tool_trace"], ["get_funnel"])
        self.assertTrue(result["evidence"])
        self.assertEqual(provider.call_count, 2)
        messages = provider.call_args_list[1].args[2]["messages"]
        tool_messages = [message for message in messages if message.get("role") == "tool"]
        self.assertEqual(len(tool_messages), 1)
        self.assertEqual(tool_messages[0]["tool_call_id"], "fixture-call-1")
        self.assertIn("strict_funnel", tool_messages[0]["content"])

    @patch("agent.app.call_llm")
    def test_unbounded_tool_loop_is_stopped(self, provider):
        provider.return_value = reply(calls=[tool_call()])
        result = llm_answer(self.question)
        self.assert_safe_fallback(result)
        self.assertLessEqual(provider.call_count, 4)


if __name__ == "__main__":
    unittest.main()
