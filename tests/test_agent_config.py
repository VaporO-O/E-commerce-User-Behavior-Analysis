import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent import app
from agent.config import load_provider


class ProviderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "provider.env"
        path.write_text("OPENAI_BASE_URL=https://example.invalid/v1/\n"
                        "OPENAI_MODEL=demo\nOPENAI_API_KEY=fixture-only\n", encoding="utf-8-sig")
        env = patch.dict(os.environ, {"AGENT_ENV_FILE": str(path)}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_compatible_endpoint(self):
        load_provider()
        self.assertTrue(app.model_configured())
        self.assertEqual(os.environ["AGENT_LLM_URL"], "https://example.invalid/v1/chat/completions")
        self.assertEqual(os.environ["AGENT_MODEL"], "demo")

    def test_key_stays_with_its_endpoint(self):
        os.environ["AGENT_LLM_URL"] = "https://other.invalid/v1/chat/completions"
        load_provider()
        self.assertNotIn("AGENT_API_KEY", os.environ)
        self.assertFalse(app.model_configured())

    @patch("agent.app.call_llm")
    def test_churn_sample_is_never_sent_to_provider(self, provider):
        load_provider()
        call = {"id": "test", "function": {"name": "get_churn_priority", "arguments": "{}"}}
        provider.side_effect = [{"choices": [{"message": {"tool_calls": [call]}}]},
                                {"choices": [{"message": {"content": "名单按流失风险排序。"}}]}]
        result = app.llm_answer("流失名单有多少人？")
        self.assertEqual(result["mode"], "llm")
        payload = provider.call_args.args[2]
        self.assertNotIn("user_id", str(payload))
        self.assertNotIn("fixture-only", str(result))
