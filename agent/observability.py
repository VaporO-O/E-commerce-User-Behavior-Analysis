"""Request-local spans, bounded in-memory history and optional Langfuse OTLP/HTTP."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from math import ceil
import os
import secrets
from statistics import median
from threading import BoundedSemaphore, Lock
from time import perf_counter_ns, time_ns
from urllib.parse import urlsplit

import httpx


_ACTIVE = ContextVar("workbench_trace", default=None)
TOOLS = {"get_kpis", "get_funnel", "get_rfm", "get_data_quality", "get_churn_priority",
         "get_metric_definition", "query_sql", "query_source"}
MODES = {"analysis", "llm", "cached_plan", "deterministic", "source_model",
         "source_local", "clarification", "knowledge"}


def percentile(values, q):
    ordered = sorted(values)
    if ordered and q == .5:
        return round(median(ordered), 2)
    return ordered[ceil(len(ordered) * q) - 1] if ordered else None


class Trace:
    def __init__(self):
        self.id = secrets.token_hex(16)
        self.start = time_ns()
        self.clock = perf_counter_ns()
        self.spans = []
        self.lock = Lock()

    def now(self):
        return self.start + (perf_counter_ns() - self.clock)

    def finish(self, turn, code):
        self.end = self.now()
        outcome = "error" if code >= 400 else "ok"
        if turn.get("input_error") or (turn.get("analysis") or {}).get("status") == "blocked":
            outcome = "blocked"
        elif turn.get("mode") == "clarification":
            outcome = "clarification"
        mode = turn.get("mode")
        models = [s for s in self.spans if s["name"] == "model"]
        tokens = sum(s.get("tokens", 0) for s in models)
        if not models and type(turn.get("tokens")) is int:
            tokens = turn["tokens"]
        return {"id": self.id, "start_ms": self.start // 1000000,
                "ms": round((self.end-self.start)/1e6, 2), "http": code, "outcome": outcome,
                "mode": mode if mode in MODES else "other", "tokens": tokens,
                "model_calls": len(models), "fallback": bool(turn.get("fallback_reason")),
                "spans": [{"name": s["name"], "ms": round((s["end"]-s["start"])/1e6, 2),
                           "failed": s["failed"]} for s in self.spans]}


@contextmanager
def collect():
    trace = Trace()
    token = _ACTIVE.set(trace)
    try:
        yield trace
    finally:
        _ACTIVE.reset(token)


def observed(stage):
    """Capture only fixed stage names and timing. Never serialize arguments or exceptions."""
    def decorate(fn):
        @wraps(fn)
        def call(*args, **kwargs):
            trace = _ACTIVE.get()
            if trace is None:
                return fn(*args, **kwargs)
            name = stage
            if stage == "tool":
                candidate = args[0] if args else kwargs.get("name")
                if isinstance(candidate, str) and candidate in TOOLS:
                    name = candidate
            span = {"name": name, "start": trace.now(), "failed": True}
            try:
                result = fn(*args, **kwargs)
                if stage == "model" and isinstance(result, dict):
                    usage = result.get("usage")
                    if isinstance(usage, dict) and type(usage.get("total_tokens")) is int:
                        span["tokens"] = max(0, usage["total_tokens"])
                span["failed"] = False
                return result
            finally:
                span["end"] = trace.now()
                with trace.lock:
                    trace.spans.append(span)
        return call
    return decorate


def otlp(trace, row):
    root = secrets.token_hex(8)
    def span(name, start, end, failed, attrs, parent=None):
        data = {"traceId": trace.id, "spanId": secrets.token_hex(8) if parent else root,
                "name": name, "kind": 1, "startTimeUnixNano": str(start), "endTimeUnixNano": str(end),
                "status": {"code": 2 if failed else 1},
                "attributes": [{"key": key, "value": {"stringValue": str(value)}} for key, value in attrs.items()]}
        if parent:
            data["parentSpanId"] = parent
        return data

    fields = {f"langfuse.trace.metadata.{k}": row[k]
              for k in ("mode", "outcome", "tokens", "model_calls", "fallback", "http")}
    spans = [span("commerce.ask", trace.start, trace.end, row["outcome"] in {"error", "blocked"}, fields)]
    for step in trace.spans:
        attrs = {}
        if step["name"] == "model":
            attrs["langfuse.observation.type"] = "generation"
            if "tokens" in step:
                attrs["gen_ai.usage.total_tokens"] = step["tokens"]
        elif step["name"] in TOOLS:
            attrs["langfuse.observation.type"] = "tool"
        spans.append(span(step["name"], step["start"], step["end"], step["failed"], attrs, root))
    return {"resourceSpans": [{"resource": {"attributes": [
        {"key": "service.name", "value": {"stringValue": "commerce-agent"}}]},
        "scopeSpans": [{"scope": {"name": "commerce-agent"}, "spans": spans}]}]}


class Monitor:
    def __init__(self):
        self.history = deque(maxlen=500)
        self.lock = Lock()
        self.sent = self.failed = self.dropped = 0
        self.slots = BoundedSemaphore(32)
        self.pool = None
        self.state = "disabled"
        if os.getenv("LANGFUSE_ENABLED") != "1":
            return
        self.state = "invalid"
        self.base = os.getenv("LANGFUSE_BASE_URL", "").rstrip("/")
        self.secret = os.getenv("LANGFUSE_SECRET_KEY")
        self.project = os.getenv("LANGFUSE_PROJECT_ID")
        try:
            url = urlsplit(self.base)
            local = url.hostname in {"127.0.0.1", "localhost", "::1"}
            if (not url.hostname or url.username or url.password or url.query or url.fragment or
                    not (url.scheme == "https" or local and url.scheme == "http") or
                    not self.secret or not self.project):
                return
        except ValueError:
            return
        self.state = "enabled"
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="observability")

    def close(self):
        if self.pool:
            self.pool.shutdown(wait=True)

    def export(self, trace, row):
        try:
            response = httpx.post(self.base + "/api/public/otel/v1/traces", json=otlp(trace, row),
                                  headers={"Authorization": "Bearer " + self.secret,
                                           "langfuse-project-id": self.project,
                                           "x-langfuse-ingestion-version": "4"},
                                  timeout=3, trust_env=False, follow_redirects=False)
            response.raise_for_status()
            if response.content and int(response.json().get("partialSuccess", {}).get("rejectedSpans", 0)):
                raise ValueError("partial export")
            with self.lock:
                self.sent += 1
        except Exception:
            with self.lock:
                self.failed += 1
        finally:
            self.slots.release()

    def record(self, owner, sid, trace, turn, code):
        row = trace.finish(turn, code)
        with self.lock:
            self.history.append((owner, sid, row))
        if self.pool:
            if self.slots.acquire(blocking=False):
                try:
                    self.pool.submit(self.export, trace, row)
                    return
                except RuntimeError:
                    self.slots.release()
            with self.lock:
                self.dropped += 1

    def forget(self, owner, sid):
        with self.lock:
            self.history = deque((r for r in self.history if r[:2] != (owner, sid)), maxlen=500)

    def summary(self, owner):
        with self.lock:
            rows = [r for key, _, r in reversed(self.history) if key == owner]
            exporter = {"state": self.state, "sent": self.sent, "failed": self.failed, "dropped": self.dropped}
        times = [r["ms"] for r in rows]
        return {"requests": len(rows), "p50_ms": percentile(times, .5), "p95_ms": percentile(times, .95),
                "errors": sum(r["outcome"] == "error" for r in rows),
                "blocked": sum(r["outcome"] == "blocked" for r in rows),
                "tokens": sum(r["tokens"] for r in rows), "model_calls": sum(r["model_calls"] for r in rows),
                "cache_hits": sum(r["mode"] == "cached_plan" for r in rows),
                "fallbacks": sum(r["fallback"] for r in rows), "recent": rows[:25], "langfuse": exporter}
