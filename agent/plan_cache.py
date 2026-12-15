"""Short-lived, process-local plan reuse for the web endpoint only."""
from __future__ import annotations

from collections import OrderedDict
from hashlib import sha256
import os
from threading import Lock
from time import monotonic

from agent import app, briefs


class RecentPlans:
    def __init__(self, ttl=300, capacity=128):
        self.ttl = ttl
        self.capacity = capacity
        self._plans = OrderedDict()
        self._lock = Lock()

    def answer(self, question):
        if not app.model_configured():
            return app.deterministic_answer(question)
        key = (os.getenv("AGENT_MODEL"), os.getenv("AGENT_LLM_URL"),
               sha256(question.strip().encode()).digest())
        with self._lock:
            saved = self._plans.get(key)
            if saved and saved[0] <= monotonic():
                del self._plans[key]
                saved = None
        if saved:
            refreshed = self._execute(question, saved[1])
            if refreshed:
                return refreshed
        response = app.llm_answer(question)
        if response.get("answer_source") == "tool_report" and all(
                item["result"]["status"] in {"snapshot", "definition"} for item in response["results"]):
            # Only store names and metric IDs. Rebind dates and verify source files on every hit.
            plan = tuple((item["tool"], item["arguments"].get("metric")) for item in response["results"])
            with self._lock:
                self._plans[key] = (monotonic() + self.ttl, plan)
                self._plans.move_to_end(key)
                while len(self._plans) > self.capacity:
                    self._plans.popitem(last=False)
        return response

    @staticmethod
    def _execute(question, plan):
        steps = [{"node": "reuse_plan"}]
        results = []
        try:
            query = app.extract_date_args(question)
            for name, metric in plan:
                args = ({"metric": metric} if metric else {}) if name == "get_metric_definition" else query
                start = monotonic()
                result = app.dispatch_tool(name, args)
                results.append({"tool": name, "arguments": args, "result": result})
                steps.append({"node": "tool", "name": name, "status": result["status"],
                              "ms": round((monotonic()-start)*1000)})
        except ValueError:
            return None
        if not briefs.report_ready(question, query, results):
            return None
        return {"mode": "cached_plan", "answer_source": "tool_report", "tokens": 0,
                "answer": briefs.render(question, query, results), "query": query,
                "results": results, "evidence": app.merge_evidence(results),
                "tool_trace": [item["tool"] for item in results],
                "workflow": steps + [{"node": "render"}, {"node": "verify", "status": "pass"}]}


web_plans = RecentPlans()
