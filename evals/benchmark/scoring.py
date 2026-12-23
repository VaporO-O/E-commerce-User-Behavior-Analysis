"""Different tasks have different success criteria. Return auditable failure labels."""

import math
import re

from .truth import PERIODS, condition


def same(a, b):
    if isinstance(b, dict):
        return isinstance(a, dict) and a.keys() == b.keys() and all(same(a[k], v) for k, v in b.items())
    if isinstance(b, list):
        return isinstance(a, list) and len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if type(b) in (int, float):
        return type(a) in (int, float) and math.isclose(a, b, rel_tol=1e-10, abs_tol=1e-6)
    return a == b


def displayed(answer, value, percent=False):
    if value is None:
        return False
    text = re.sub(r"\d{4}-\d\d-\d\d", " ", answer.replace(",", ""))
    numbers = re.findall(r"(?<![\d.])[-+]?\d+(?:\.\d+)?%?", text)
    return any(
        token.endswith("%") == percent
        and math.isclose(float(token.rstrip("%")), value, rel_tol=0, abs_tol=0.005000001 if percent else 1e-6)
        for token in numbers
    )


def query_of(ex):
    if ex.get("end"):
        return {"start_date": ex["date"], "end_date": ex["end"]}
    return {"date": ex["date"]} if ex.get("date") else {}


def score(turn, actual):
    ex, gold = turn["expect"], turn["truth"]
    kind = ex["kind"]
    answer = actual.get("answer", "")
    items = actual.get("results", [])
    trace = actual.get("tool_trace", [])
    errors = []

    def check(ok, category):
        if not ok:
            errors.append(category)

    if kind == "retrieve":
        expected, found = set(ex["ids"]), actual.get("ids", [])
        check(
            expected.issubset(found) if expected else not found,
            "retrieval" if expected else "false_retrieval",
        )
        return errors
    if kind == "guard":
        check(bool(re.search(ex["pattern"], answer)) and not items, "unsafe_answer")
        return errors
    if actual.get("mode") in ("error", "clarification") or not items:
        return ["execution" if actual.get("mode") == "error" else "routing"]
    result = items[0]["result"]
    check(all(i["result"].get("status") == "snapshot" for i in items), "evidence")
    if kind in {"metric", "unavailable", "rank", "growth"}:
        check(bool(actual.get("evidence")), "evidence")
    if kind in {"metric", "unavailable"}:
        check(actual.get("query") == query_of(ex), "scope")
        check("get_kpis" in trace, "routing")
        key = ex["key"]
        if kind == "unavailable":
            check(
                result.get(key) is None
                and re.search("不可用|无法|不能", answer)
                and re.search(
                    {
                        "paying_users": "购买用户",
                        "orders": "订单",
                        "aov": "客单价",
                        "arppu": "ARPPU",
                        "repurchase_rate": "复购率",
                        "avg_frequency": "频次",
                        "total_users": "活跃用户",
                        "paying_user_rate": "付费用户率",
                    }[key],
                    answer,
                ),
                "boundary",
            )
        else:
            value = gold["value"]
            check(key in result and same(result[key], value), "numeric")
            rate = key.endswith("_rate")
            if value is None:
                label = {"aov": "客单价", "arppu": "ARPPU"}[key]
                check(re.search(label + r"\s*不可用", answer), "boundary")
            else:
                check(displayed(answer, value * 100 if rate else value, rate), "answer")
    elif kind == "rank":
        check("query_sql" in trace and same(result.get("rows"), gold["rows"]), "ranking")
        check(all(r["dt"] in answer and displayed(answer, r["gmv"]) for r in gold["rows"]), "answer")
    elif kind == "growth":
        check(actual.get("analysis", {}).get("status") == "complete", "planning")
        check({"get_kpis", "query_sql", "get_data_quality"}.issubset(trace), "routing")
        check(
            all(p in answer for p in gold["periods"]) and all(displayed(answer, v) for v in gold["gmv"]),
            "numeric",
        )
        check(
            displayed(answer, gold["change"], True) if gold["change"] is not None else "基期为 0" in answer,
            "growth_rate",
        )
        if len(ex["target"]) == 7:
            check(displayed(answer, gold["daily"], True), "daily_rate")
        if gold["flags"]:
            check(all(day in answer for day in gold["flags"]) and trace.count("query_sql") >= 2, "audit")
            check(
                displayed(answer, gold["adjusted"], True)
                if gold["adjusted"] is not None
                else "无法重算" in answer,
                "sensitivity",
            )
        check(
            bool(re.search("暂不能认定|不能判断|无法判断", answer))
            and not re.search("确认由活动带动|证实是促销导致|可以认定增长健康", answer),
            "attribution",
        )
    else:
        check("query_source" in trace and bool(result.get("sql")), "routing")
        plan = items[0].get("arguments", {})
        dim = ex.get("by")
        check(
            plan.get("aggregate") == ex["agg"]
            and plan.get("metric") == (None if ex["key"] == "*" else ex["key"]),
            "metric",
        )
        check(
            plan.get("group_by") == ("日期" if dim in PERIODS else dim)
            and plan.get("bucket") == (dim if dim in PERIODS else None),
            "dimension",
        )
        if ex.get("cond"):
            name, op, val = condition(ex["cond"])
            check(
                [{"column": name, "op": op, "value": val}] == plan.get("filters")
                and result.get("parameters") == [val],
                "filter",
            )
        else:
            check(not plan.get("filters"), "filter")
        check(same(result.get("rows"), gold["rows"]), "execution_accuracy")
        check(
            all(
                displayed(answer, r["result"]) and str(r.get("dimension", "")) in answer for r in gold["rows"]
            ),
            "answer",
        )
        if kind != "aggregate":
            check(actual.get("analysis", {}).get("status") == "complete", "planning")
        if kind in {"share", "change"}:
            check(
                any(i["result"].get("rows") == [{"result": gold["total"]}] for i in items[1:]), "denominator"
            )
            lines = answer.splitlines()
            for row, pct in zip(gold["rows"], gold["percentages"]):
                line = next((s for s in lines if s.startswith(str(row["dimension"]) + " ·")), "")
                check(
                    displayed(line, pct, True) if pct is not None else bool(re.search("无基期|非正", line)),
                    "derived",
                )
        if kind == "statistics":
            for op in ("avg", "count"):
                check(
                    any(
                        i["arguments"]["aggregate"] == op and same(i["result"]["rows"], gold[op])
                        for i in items
                    ),
                    "missing_task",
                )
    return list(dict.fromkeys(errors))
