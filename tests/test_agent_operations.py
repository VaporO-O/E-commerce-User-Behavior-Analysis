"""No external service, provider credentials, or real user sessions are needed."""
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

from agent import app, evaluation, observability
from agent.api import create_app


class OperationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        env = patch.dict(os.environ, {"LANGFUSE_ENABLED": "0"})
        env.start()
        self.addCleanup(env.stop)
        self.api = create_app(self.root / "test.db", app.deterministic_answer)
        self.client = TestClient(self.api)

    def metrics(self):
        return self.client.get("/api/evaluations").json()["runtime"]

    def test_trace_scope_history_and_delete(self):
        sid = self.client.post("/api/sessions").json()["id"]
        params = {"session_id": sid, "question": "分析 11 月销售额增长的原因，并判断增长是否健康。"}
        self.client.post("/api/preview", json=params)
        self.assertEqual(self.metrics()["requests"], 0)
        answer = self.client.post("/api/ask", json=params).json()
        trace_id = answer["trace_id"]
        row = self.metrics()["recent"][0]
        self.assertEqual(row["id"], trace_id)
        self.assertEqual(row["outcome"], "ok")
        self.assertIn("get_kpis", [s["name"] for s in row["spans"]])
        self.assertNotIn(params["question"], json.dumps(row, ensure_ascii=False))
        self.assertEqual(self.client.get("/api/sessions/" + sid).json()["turns"][0]["trace_id"], trace_id)
        self.assertEqual(TestClient(self.api).get("/api/evaluations").json()["runtime"]["requests"], 0)
        stale = self.client.post("/api/ask", json=params | {"revision": 0})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(self.metrics()["errors"], 1)
        self.client.delete("/api/sessions/" + sid)
        self.assertEqual(self.metrics()["requests"], 0)

    def test_stateless_not_shared_between_visitors(self):
        self.client.post("/api/ask", json={"question": "11 月 17 日 GMV 是多少？"})
        self.assertEqual(self.metrics()["requests"], 1)
        self.assertEqual(self.metrics()["langfuse"]["state"], "disabled")
        self.assertEqual(TestClient(self.api).get("/api/evaluations").json()["runtime"]["requests"], 0)

    def test_offline_is_separate_and_never_calls_provider(self):
        path = "/api/evaluations/offline"
        self.assertEqual(self.client.post(path).status_code, 400)
        with patch("agent.app.call_llm", side_effect=AssertionError) as call:
            result = self.client.post(path, headers={"x-evaluate": "offline"}).json()
            call.assert_not_called()
        self.assertEqual([s["passed"] for s in result["suites"]], [20, 5])
        self.assertEqual(result["retrieval"]["top1_hits"], 27)
        center = self.client.get("/api/evaluations").json()
        self.assertEqual(center["offline"], result)
        self.assertEqual(center["runtime"]["requests"], 0)
        self.assertEqual([s["passed"] for s in center["archive"]], [10, 19, 5])
        self.assertNotIn("response", center["archive"][0]["cases"][0])
        self.assertEqual(center["archive"][1]["cases"][2]["status"], "fail")

    def test_failed_or_concurrent_run_does_not_overwrite_latest(self):
        center = evaluation.EvaluationCenter()
        center.latest = {"test": 1}
        with center.lock:
            self.assertIsNone(center.run())
        with patch("agent.evaluation.offline", side_effect=ValueError), self.assertRaises(ValueError):
            center.run()
        self.assertEqual(center.latest, {"test": 1})
        self.assertFalse(center.lock.locked())

    def test_exact_content_cache_never_skips_digest_or_shares_editable_rows(self):
        path = self.root / "a.csv"
        path.write_bytes(b"dt,gmv\na,100\n")
        entry = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        with patch.object(app, "RESULTS", self.root), patch.object(app, "read_manifest", return_value={
            "status": "snapshot", "files": {"a.csv": entry}
        }):
            app.dataset("a.csv")["rows"][0]["gmv"] = 777
            self.assertEqual(app.dataset("a.csv")["rows"][0]["gmv"], 100)
            path.write_bytes(b"dt,gmv\na,900\n")
            self.assertEqual(app.dataset("a.csv")["status"], "unavailable")
            entry["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(app.dataset("a.csv")["rows"][0]["gmv"], 900)

    def test_langfuse_opt_in_redaction_model_count_and_failure_isolation(self):
        config = {"LANGFUSE_ENABLED": "1", "LANGFUSE_BASE_URL": "https://test.invalid",
                  "LANGFUSE_SECRET_KEY": "secret-marker", "LANGFUSE_PROJECT_ID": "project-marker"}
        with patch.dict(os.environ, config):
            with patch.dict(os.environ, {"LANGFUSE_BASE_URL": "http://remote.invalid"}):
                self.assertEqual(observability.Monitor().state, "invalid")
            for status in (200, 503):
                response = httpx.Response(status, json={}, request=httpx.Request("POST", "https://test.invalid"))
                with patch("agent.observability.httpx.post", return_value=response) as send:
                    monitor = observability.Monitor()
                    with observability.collect() as trace:
                        model = observability.observed("model")(lambda q: {"usage": {"total_tokens": 13}})
                        model("private prompt")
                        monitor.record("private owner", "private session", trace, {
                            "mode": "llm", "question": "private question", "answer": "private answer",
                            "sql": ["private sql"], "fallback_reason": "private reason"}, 200)
                    monitor.close()
                    row = monitor.summary("private owner")
                    self.assertEqual(row["tokens"], 13)
                    self.assertEqual(row["model_calls"], 1)
                    self.assertEqual(row["langfuse"]["failed"], int(status == 503))
                    self.assertEqual(send.call_args.args[0], "https://test.invalid/api/public/otel/v1/traces")
                    body = send.call_args.kwargs["json"]
                    self.assertNotIn("private", json.dumps(body))
                    self.assertNotIn("secret-marker", json.dumps(body))
                    spans = body["resourceSpans"][0]["scopeSpans"][0]["spans"]
                    self.assertEqual(spans[1]["parentSpanId"], spans[0]["spanId"])
                    self.assertEqual(spans[0]["traceId"], trace.id)

    def test_percentile_and_bounded_history(self):
        self.assertIsNone(observability.percentile([], .95))
        self.assertEqual(observability.percentile([1, 7], .5), 4)
        self.assertEqual(observability.percentile(list(range(1, 21)), .95), 19)
        m = observability.Monitor()
        for _ in range(502):
            m.record("browser", None, observability.Trace(), {"mode": "cached_plan"}, 200)
        self.assertEqual(m.summary("browser")["cache_hits"], 500)
        self.assertEqual(len(m.summary("browser")["recent"]), 25)

    def test_otlp_roundtrip_to_loopback_only(self):
        received = []

        class Collector(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                received.append((self.path, self.headers, json.loads(body)))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Collector) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with patch.dict(os.environ, {
                    "LANGFUSE_ENABLED": "1", "LANGFUSE_BASE_URL": f"http://127.0.0.1:{server.server_port}",
                    "LANGFUSE_SECRET_KEY": "test-secret", "LANGFUSE_PROJECT_ID": "test-project"
                }), TestClient(create_app(self.root / "loopback.db", app.deterministic_answer)) as client:
                    result = client.post("/api/ask", json={"question": "11月17日 GMV"}).json()
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual(len(received), 1)
        path, headers, body = received[0]
        self.assertEqual(path, "/api/public/otel/v1/traces")
        self.assertEqual(headers["Authorization"], "Bearer test-secret")
        self.assertEqual(headers["langfuse-project-id"], "test-project")
        spans = body["resourceSpans"][0]["scopeSpans"][0]["spans"]
        self.assertEqual(spans[0]["traceId"], result["trace_id"])
        self.assertIn("get_kpis", [s["name"] for s in spans])
        self.assertNotIn("11月17日", json.dumps(body, ensure_ascii=False))
