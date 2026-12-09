import os
import unittest
from unittest.mock import patch
from agent.app import (
    deterministic_answer,
    get_data_quality,
    get_funnel,
    get_metric_definition,
    llm_answer,
)


class AgentToolTests(unittest.TestCase):
    def test_funnel_exposes_both_definitions(self):
        result = get_funnel()
        self.assertTrue(result["strict_funnel"])
        self.assertTrue(result["unordered_overview"])

    def test_metric_definition_has_order_caveat(self):
        result = get_metric_definition("aov")
        self.assertIn("order_id", result["definition"]["caveat"])

    def test_anomaly_is_not_overclaimed(self):
        result = get_data_quality()
        self.assertIn(result["status"], {"snapshot", "legacy_snapshot", "unavailable"})
        self.assertIn(result["assessment"], {"manual_review", "normal", "unavailable"})
        if result["assessment"] == "manual_review":
            self.assertIn("待", result["conclusion"])

    def test_deterministic_router_calls_quality_tool(self):
        result = deterministic_answer("11/17 GMV 暴涨能不能归因活动？")
        self.assertIn("get_data_quality", result["tool_trace"])
        self.assertEqual(result["query"]["date"], "2019-11-17")
        self.assertTrue(result["answer"])

    @patch.dict(
        os.environ, {"AGENT_LLM_URL": "http://test.local", "AGENT_API_KEY": "test"}
    )
    @patch("agent.app.call_llm")
    def test_llm_mode_returns_after_tool_result(self, call_llm):
        call_llm.side_effect = [
            {
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "function": {
                                        "name": "get_funnel",
                                        "arguments": "{}",
                                    },
                                }
                            ]
                        }
                    }
                ]
            },
            {"choices": [{"message": {"content": "严格漏斗和无序行为总览采用不同口径。"}}]},
        ]
        result = llm_answer("严格漏斗和无序总览有何不同？")
        self.assertEqual(result["mode"], "llm")
        self.assertEqual(result["tool_trace"], ["get_funnel"])
        self.assertIn("不同口径", result["answer"])
        self.assertEqual(call_llm.call_count, 2)


if __name__ == "__main__":
    unittest.main()
