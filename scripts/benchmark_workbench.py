"""Repeatable local benchmarks. No provider, browser, network or session writes."""
import json
from statistics import median
from time import perf_counter
from math import ceil
from unittest.mock import patch

from agent import app, dialogue, visuals


def growth():
    turn, _ = dialogue.respond("分析 11 月销售额增长的原因，并判断增长是否健康。", {}, app.deterministic_answer)
    return turn["answer"], visuals.charts_for(turn)


def measure(fn, runs=40):
    expected = fn()
    timings = []
    for _ in range(runs):
        start = perf_counter()
        actual = fn()
        timings.append((perf_counter() - start) * 1000)
        if actual != expected:
            raise RuntimeError("结果不一致，不能比较计时。")
    return {"runs": runs, "median_ms": round(median(timings), 3),
            "p95_ms": round(sorted(timings)[ceil(.95 * runs)-1], 3)}


if __name__ == "__main__":
    results = {}
    for name, fn in [("dashboard", app.dashboard), ("growth", growth)]:
        with patch.object(app, "_parse_snapshot", app._parse_snapshot.__wrapped__):
            expected = fn()
            uncached = measure(fn)
        if fn() != expected:
            raise RuntimeError("启用缓存后结果改变。")
        results[name] = {"uncached": uncached, "cached": measure(fn)}
    print(json.dumps(results, indent=2))
