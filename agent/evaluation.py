"""Fixed public suites. Keep archived inference and live offline regression separate."""
from datetime import datetime, timezone
import json
from threading import Lock
from time import perf_counter

from agent import app, dialogue, visuals
from agent.observability import percentile
from evals.business import evaluate_case, evaluate_sql, load_cases, sql_cases
from scripts.evaluate_knowledge import evaluate as retrieval


ARCHIVES = (
    ("优化前 · 业务题", "reviewed/agent_real_model_eval.json"),
    ("优化后 · 业务题", "optimized/reviewed/agent_real_model_eval.json"),
    ("Text-to-SQL", "agent_sql_real_model_eval.json"),
)


def summarize(name, cases, **info):
    times = [c["response"]["elapsed_ms"] for c in cases
             if isinstance(c["response"].get("elapsed_ms"), (float, int))]
    return {"name": name, **info, "passed": sum(c["status"] == "pass" for c in cases),
            "total": len(cases), "p50_ms": percentile(times, .5), "p95_ms": percentile(times, .95),
            "cases": [{"id": c["id"], "question": c["question"], "status": c["status"],
                       "ms": c["response"].get("elapsed_ms"),
                       "checks": [r for r in c["checks"] if r["status"] != "pass"]} for c in cases]}


def archive():
    result = []
    for name, path in ARCHIVES:
        try:
            data = json.loads((app.ROOT / "reports" / "evaluation" / path).read_text(encoding="utf-8-sig"))
            report = data["business"]
            result.append(summarize(name, report["cases"], date=data.get("inference_at") or data["generated_at"],
                                    tokens=report["tokens"], fallbacks=report["fallback_count"]))
        except (OSError, ValueError, KeyError, TypeError):
            result.append({"name": name, "unavailable": True})
    return result


def offline():
    suites = []
    for name, cases, score in (("业务题", load_cases(), evaluate_case), ("Text-to-SQL", sql_cases(), evaluate_sql)):
        results = []
        for case in cases:
            question = case["question"] if isinstance(case, dict) else case[1]
            start = perf_counter()
            try:
                turn, _ = dialogue.respond(question, {}, app.deterministic_answer)
                turn["charts"] = visuals.charts_for(turn)
                turn["elapsed_ms"] = round((perf_counter()-start)*1000, 2)
                results.append(score(case, turn, mode="deterministic"))
            except Exception:
                results.append({"id": case["id"] if isinstance(case, dict) else case[0], "question": question,
                                "response": {}, "status": "fail", "checks": [
                                    {"status": "fail", "category": "execution", "detail": "执行或评分失败"}]})
        suites.append(summarize(name, results))
    return {"date": datetime.now(timezone.utc).isoformat(), "suites": suites,
            "retrieval": retrieval(), "version": app.read_manifest().get("metric_version")}


class EvaluationCenter:
    def __init__(self):
        self.latest = None
        self.lock = Lock()

    def run(self):
        if not self.lock.acquire(blocking=False):
            return None
        try:
            self.latest = offline()
            return self.latest
        finally:
            self.lock.release()
