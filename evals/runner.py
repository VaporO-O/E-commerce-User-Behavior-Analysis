"""Offline benchmark CLI; the only real-model operation here is scoring a saved replay."""

import argparse
from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
from statistics import mean
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

from agent import app, dynamic, knowledge
from agent.observability import percentile
from .benchmark.dataset import COUNTS, SPLITS, load, review
from .benchmark.execute import respond
from .benchmark.scoring import score
from .benchmark.truth import ROOT

EXPERIMENTS = {
    "rag": ("rag", ["bm25", "tfidf", "hybrid", "baseline", "current"]),
    "memory": ("memory", ["no_memory", "current"]),
    "sql": ("sql", ["no_alias", "current"]),
    "planning": ("planning", ["single", "current"]),
    "performance": ("business", ["uncached", "current"]),
}


def evaluate(case, variant="current", replay=None):
    state, details, labels = {}, [], []
    start = perf_counter()
    for i, turn in enumerate(case["turns"]):
        try:
            if replay is not None:
                actual = replay["result"]
            else:
                actual, state = respond(
                    case, turn["question"], {} if variant == "no_memory" else state, variant
                )
        except (ValueError, RuntimeError, KeyError, TypeError) as exc:
            actual = {"mode": "error", "error": type(exc).__name__}
        errors = score(turn, actual)
        if errors and i and case["suite"] == "memory":
            errors.insert(0, "context")
        labels.extend(errors)
        details.append(
            {
                "question": turn["question"],
                "expected": turn["truth"],
                "checks": errors,
                "answer": actual.get("answer", ""),
                "mode": actual.get("mode"),
                "query": actual.get("query"),
                "tools": actual.get("tool_trace", []),
                "hits": actual.get("ids", []),
                "error": actual.get("error"),
                "steps": [s["id"] for s in actual.get("analysis", {}).get("steps", [])],
                "sql": [x["result"]["sql"] for x in actual.get("results", []) if x["result"].get("sql")],
            }
        )
    elapsed = round((perf_counter() - start) * 1000, 2)
    return {
        "id": case["id"],
        "suite": case["suite"],
        "split": case["split"],
        "origin": case["origin"],
        "family": case["family"],
        "trace_id": replay["usage"]["id"] if replay else uuid4().hex,
        "status": "fail" if labels else "pass",
        "failures": list(dict.fromkeys(labels)),
        "ms": replay["usage"]["ms"] if replay else elapsed,
        "turns": details,
    }


def summary(rows):
    times = [r["ms"] for r in rows]
    metrics = {
        "total": len(rows),
        "passed": sum(r["status"] == "pass" for r in rows),
        "p50_ms": percentile(times, 0.5),
        "p95_ms": percentile(times, 0.95),
        "failures": dict(Counter(f for r in rows for f in r["failures"])),
    }
    if rows and all(r["suite"] == "rag" for r in rows):
        pairs = [(r["turns"][0]["expected"]["ids"], r["turns"][0]["hits"]) for r in rows]
        pos = [(set(a), b) for a, b in pairs if a]
        metrics.update(
            positive=len(pos),
            negative=len(pairs) - len(pos),
            top1=sum(bool(b) and b[0] in a for a, b in pos),
            recall3=round(mean(len(a.intersection(b)) / len(a) for a, b in pos), 4) if pos else None,
            mrr3=round(mean(next((1 / i for i, k in enumerate(b, 1) if k in a), 0) for a, b in pos), 4)
            if pos
            else None,
            abstained=sum(not a and not b for a, b in pairs),
        )
    if rows and all(r["suite"] == "sql" for r in rows):
        metrics["exact_rows"] = sum(
            bool(r["turns"][0]["sql"]) and "execution_accuracy" not in r["failures"] for r in rows
        )
    return metrics


def run(cases, variant="current"):
    # Process-local switches are for the CLI only. Never modify a serving process.
    with ExitStack() as stack:
        stack.enter_context(patch.object(app, "call_llm", side_effect=AssertionError("offline only")))
        if variant == "no_alias":
            stack.enter_context(patch.dict(dynamic.ALIASES, {}, clear=True))
        if variant == "uncached":
            stack.enter_context(patch.object(app, "_parse_snapshot", app._parse_snapshot.__wrapped__))
        return [evaluate(c, variant) for c in cases]


def compare(before, after):
    if before["dataset"] != after["dataset"]:
        raise ValueError("题库或基准数据不一致，拒绝比较")

    def index(record):
        rows = {r["id"]: r["status"] for r in record["cases"]}
        if len(rows) != len(record["cases"]) or not rows or set(rows.values()) - {"pass", "fail"}:
            raise ValueError("用例编号重复、缺失或成绩无效")
        return rows

    a, b = index(before), index(after)
    if a.keys() != b.keys():
        raise ValueError("比较范围不一致")
    return {
        "fixed": [i for i in a if a[i] != b[i] and b[i] == "pass"],
        "regressed": [i for i in a if a[i] != b[i] and b[i] == "fail"],
    }


def experiments(cases, chosen):
    out = {}
    for name, (suite, variants) in EXPERIMENTS.items():
        if chosen not in (name, "all"):
            continue
        group = [c for c in cases if c["suite"] == suite and c["split"] != "test"]
        if not group:
            raise ValueError("实验需要相应模块的开发集或验证集")
        series = {}
        for v in variants:
            rows = run(group, v)
            metrics = summary(rows)
            if name == "performance":
                samples = []
                for _ in range(3):
                    sample = run(group, v)
                    if [r["turns"] for r in sample] != [r["turns"] for r in rows]:
                        raise RuntimeError("多次运行输出有差异")
                    samples.extend(r["ms"] for r in sample)
                metrics.update(
                    p50_ms=percentile(samples, 0.5), p95_ms=percentile(samples, 0.95), timed=len(samples)
                )
            series[v] = metrics | {"failed_ids": [r["id"] for r in rows if r["status"] == "fail"]}
        out[name] = series
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--suite", choices=["all", *COUNTS], default="all")
    p.add_argument("--split", choices=[*SPLITS, "all", "development"], default="dev")
    p.add_argument("--mode", choices=["offline"], default="offline")
    p.add_argument("--experiment", choices=["all", *EXPERIMENTS])
    p.add_argument("--compare", nargs=2, type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--replay", type=Path)
    p.add_argument("--audit", action="store_true")
    args = p.parse_args()
    if args.compare:
        result = compare(*(json.loads(path.read_text(encoding="utf8")) for path in args.compare))
        print(json.dumps(result, ensure_ascii=False))
        return
    bank, digest = load()
    if args.audit:
        print(json.dumps({"dataset": digest, "similar": review(bank)}, ensure_ascii=False, indent=2))
        return
    cases = [
        c
        for c in bank
        if args.suite in ("all", c["suite"])
        and (args.split in ("all", c["split"]) or args.split == "development" and c["split"] != "test")
    ]
    if not cases:
        p.error("没有符合条件的用例")
    report = {
        "dataset": digest,
        "created": datetime.now(timezone.utc).isoformat(),
        "corpus": knowledge.index().version,
        "suite": args.suite,
        "split": args.split,
        "engine": "offline",
        "human_review": "pending",
    }
    if args.replay:
        saved = [json.loads(line) for line in args.replay.read_text(encoding="utf8").splitlines()]
        by_id = {c["id"]: c for c in cases if c["suite"] == "sql" and c["split"] == "dev"}
        if (
            not saved
            or len({r["model"] for r in saved}) != 1
            or len(set(r["case"] for r in saved)) != len(saved)
            or any(r["dataset"] != digest or r["case"] not in by_id for r in saved)
        ):
            p.error("回放数据不匹配")
        rows = [evaluate(by_id[r["case"]], replay=r) for r in saved]
        report.update(
            engine="model_plan",
            suite="sql",
            split="dev",
            model=saved[0]["model"],
            tokens=sum(r["usage"]["tokens"] for r in saved),
            calls=sum(r["usage"]["model_calls"] for r in saved),
        )
    else:
        rows = run(cases)
    report.update(
        summary=summary(rows),
        cases=rows,
        suites={
            s: summary([r for r in rows if r["suite"] == s]) for s in sorted(set(r["suite"] for r in rows))
        },
        splits={
            s: summary([r for r in rows if r["split"] == s]) for s in sorted(set(r["split"] for r in rows))
        },
    )
    if args.experiment:
        if args.replay or args.split == "test":
            p.error("消融仅允许离线开发与验证样本")
        report["experiments"] = experiments(cases, args.experiment)
    path = args.out or ROOT / "tmp/agent_runtime" / ("benchmark-" + uuid4().hex[:10] + ".json")
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("x", encoding="utf8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2, allow_nan=False)
    print(path)
    for name, v in report["suites"].items():
        print(name, v["passed"], "/", v["total"], v["failures"])


if __name__ == "__main__":
    main()
