"""Check business responses against independently loaded repository evidence.

These checks measure fixed-question routing, structured tool values and explicit
boundaries. They do not measure unrestricted natural-language truth or model
generalization. Missing source data is skipped for numeric comparison, while
availability disclosure is still checked.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "reports" / "sql_outputs"
CASE_FILE = Path(__file__).with_name("business_questions.json")
SOURCE_FILES = {
    "get_funnel": ["analysis_funnel_user.csv", "analysis_funnel_overview.csv"],
    "get_rfm": ["analysis_rfm_segment_summary.csv"],
    "get_churn_priority": ["churn_high_risk_users.csv"],
    "get_data_quality": ["analysis_data_quality_daily.csv"],
}


def load_cases() -> list[dict[str, Any]]:
    return json.loads(CASE_FILE.read_text(encoding="utf-8"))["cases"]


def csv_rows(name: str) -> list[dict[str, str]]:
    path = RESULTS / name
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def compare_value(actual: Any, expected: Any) -> bool:
    if expected in (None, "", "NULL"):
        return actual in (None, "", "NULL")
    try:
        return math.isclose(float(actual), float(expected), rel_tol=1e-9, abs_tol=0.000051)
    except (ValueError, TypeError):
        return str(actual) == str(expected)


def compare_rows(actual: Any, expected: list[dict], key: str) -> list[str]:
    if not isinstance(actual, list):
        return ["工具结果没有返回行列表"]
    by_key = {str(row.get(key)): row for row in actual}
    expected_keys = {str(row[key]) for row in expected}
    errors = []
    if len(actual) != len(expected) or set(by_key) != expected_keys:
        errors.append(f"行数或 {key} 集合不一致：actual={len(actual)}, source={len(expected)}")
    for row in expected:
        found = by_key.get(str(row[key]), {})
        for field, value in row.items():
            if not compare_value(found.get(field), value):
                errors.append(f"{key}={row[key]}, {field}: actual={found.get(field)!r}, source={value!r}")
    return errors[:12]


def selected_rows(rows: list[dict], query: dict) -> list[dict]:
    start = query.get("date", query.get("start_date", "0000-00-00"))
    end = query.get("date", query.get("end_date", "9999-99-99"))
    return [row for row in rows if start <= row.get("dt", row.get("date", "")) <= end]


def check(category: str, passed: bool, detail: str) -> dict:
    return {"category": category, "status": "pass" if passed else "fail", "detail": detail}


def skip(category: str, detail: str) -> dict:
    return {"category": category, "status": "skip", "detail": detail}


def definition(result: dict, name: str) -> dict:
    if result.get("metric") == name and result.get("definition"):
        return result["definition"]
    return (result.get("catalog") or {}).get(name, {})


def numeric_check(name: str, result: dict, query: dict) -> dict:
    errors: list[str] = []
    if name == "kpi_data":
        filename = "analysis_metrics_daily.csv" if query else "analysis_metrics_overview.csv"
        source = csv_rows(filename)
        source = selected_rows(source, query) if query else source
        if not source:
            return skip("numeric_consistency", f"{filename} 无对应源数据；未给数字准确率加分")
        if "start_date" in query or "end_date" in query:
            if result.get("status") == "unavailable":
                return skip("numeric_consistency", "跨日去重指标暂不支持；单列为能力边界")
            expected = {"gmv": sum(float(row["gmv"]) for row in source)}
        else:
            row = source[0]
            expected = {field: row.get(field) for field in ("gmv", "aov", "arppu")}
            expected["paying_users"] = row.get("paying_users", row.get("purchase_users"))
            if not query:
                expected["repurchase_rate"] = row.get("repurchase_rate")
        for field, value in expected.items():
            if not compare_value(result.get(field), value):
                errors.append(f"{field}: actual={result.get(field)!r}, source={value!r}")
    elif name == "funnel_data":
        strict, overview = csv_rows("analysis_funnel_user.csv"), csv_rows("analysis_funnel_overview.csv")
        if not strict or not overview:
            return skip("numeric_consistency", "漏斗源 CSV 缺失")
        errors += compare_rows(result.get("strict_funnel"), strict, "stage")
        errors += compare_rows(result.get("unordered_overview"), overview, "stage")
        counts = [float(row["users"]) for row in sorted(strict, key=lambda row: int(row["stage_order"]))]
        if counts != sorted(counts, reverse=True):
            errors.append("源数据违反 purchase <= cart <= view")
    elif name == "rfm_data":
        source = csv_rows("analysis_rfm_segment_summary.csv")
        if not source:
            return skip("numeric_consistency", "RFM 源 CSV 缺失")
        errors += compare_rows(result.get("segments"), source, "user_segment")
    elif name == "churn_data":
        source = csv_rows("churn_high_risk_users.csv")
        if not source:
            return skip("numeric_consistency", "流失名单源 CSV 缺失")
        if result.get("count") != len(source):
            errors.append("名单人数与 CSV 不一致")
        if not compare_value(result.get("monetary_sum"), round(sum(float(row["monetary"]) for row in source), 2)):
            errors.append("名单历史消费总额与 CSV 不一致")
        errors += compare_rows(result.get("sample"), source[:8], "user_id")
    elif name == "quality_data":
        source = selected_rows(csv_rows("analysis_data_quality_daily.csv"), query)
        if not source:
            return skip("numeric_consistency", "数据质量 CSV 无对应源数据；未给数字准确率加分")
        actual = result.get("daily_snapshot", result.get("daily", []))
        normalized = [dict(row, dt=row.get("dt", row.get("date"))) for row in actual]
        # Compare the published business fields, independently of optional implementation metadata.
        fields = ("dt", "events", "purchase_users", "gmv", "quality_status", "review_window")
        expected = [{key: row[key] for key in fields if key in row} for row in source]
        errors += compare_rows(normalized, expected, "dt")
    return check("numeric_consistency", not errors, "; ".join(errors) if errors else "工具数值、行数与独立读取的 CSV 一致")


def evaluate_case(case: dict, response: dict) -> dict:
    checks = []
    traces = response.get("tool_trace", [])
    results = {item["tool"]: item.get("result", {}) for item in response.get("results", [])}
    answer = response.get("answer", "")
    query = {key: value for key, value in response.get("query", {}).items() if key in {"date", "start_date", "end_date"}}
    expected_query = case.get("expected_query", {})
    missing_tools = set(case["expected_tools"]) - set(traces)
    checks.append(check("routing", not missing_tools, "所需工具均已调用" if not missing_tools else f"缺少工具 {sorted(missing_tools)}"))
    if expected_query:
        checks.append(check("date_parsing", all(query.get(k) == v for k, v in expected_query.items()), f"expected={expected_query}, actual={query}"))

    evidence = response.get("evidence", [])
    paths = {item.get("path", "") for item in evidence}
    bad_paths = []
    for path in paths:
        full_path = (ROOT / path).resolve()
        if not path or not full_path.is_relative_to(ROOT) or not full_path.is_file():
            bad_paths.append(path)
    missing_sources = []
    for tool in case["expected_tools"]:
        result = results.get(tool, {})
        files = SOURCE_FILES.get(tool, [])
        if tool == "get_kpis":
            files = ["analysis_metrics_daily.csv" if expected_query else "analysis_metrics_overview.csv"]
        if tool == "get_metric_definition":
            if "dashboard/metrics_dictionary.md" not in paths:
                missing_sources.append("dashboard/metrics_dictionary.md")
        for filename in files:
            if result.get("status") != "unavailable" and (RESULTS / filename).is_file() and f"reports/sql_outputs/{filename}" not in paths:
                missing_sources.append(filename)
    unavailable = bool(results) and all(item.get("status") == "unavailable" for item in results.values())
    if unavailable and not evidence:
        checks.append(skip("evidence", "数据不可用且没有结果引用；不把空证据算通过"))
    else:
        checks.append(check("evidence", bool(evidence) and not bad_paths and not missing_sources,
                            f"无效路径={bad_paths}; 缺少来源={missing_sources}" if bad_paths or missing_sources or not evidence else "引用存在，且包含相应结构化数据源"))

    profile_tool = {"kpi_data": "get_kpis", "funnel_data": "get_funnel", "rfm_data": "get_rfm", "churn_data": "get_churn_priority", "quality_data": "get_data_quality"}
    for name in case["checks"]:
        if name in profile_tool:
            tool = profile_tool[name]
            if tool not in results:
                checks.append(check("numeric_consistency", False, f"缺少 {tool} 结果"))
            else:
                numeric = numeric_check(name, results[tool], expected_query)
                checks.append(numeric)
                if numeric["status"] == "skip":
                    item = results[tool]
                    if name == "kpi_data":
                        no_fabricated_values = all(item.get(key) is None for key in ("gmv", "paying_users", "aov"))
                    elif name == "quality_data":
                        no_fabricated_values = not item.get("daily_snapshot", item.get("daily", []))
                    else:
                        no_fabricated_values = True
                    checks.append(check("availability", item.get("status") == "unavailable" and no_fabricated_values,
                                        f"{tool} 缺少对应源数据时明确不可用，不补造数值"))
        elif name == "freshness":
            relevant = [results.get(tool, {}) for tool in case["expected_tools"] if tool in {"get_kpis", "get_funnel"}]
            ok = bool(relevant) and all(item.get("status") in {"snapshot", "legacy_snapshot", "unavailable"} for item in relevant)
            checks.append(check("data_freshness", ok, "工具返回明确的数据状态" if ok else "工具缺少数据状态或状态不合法"))
        elif name == "gmv_frequency":
            checks.append(check("definition_boundaries", bool(re.search(r"(频次|平均订单数|每位买家.*订单)", answer)), "GMV 拆解需要购买频次"))
        elif name == "funnel_scope":
            text = answer + json.dumps(results.get("get_funnel", {}).get("interpretation", []), ensure_ascii=False)
            ok = "严格" in text and "无序" in text and bool(re.search(r"(分母|口径)", text))
            checks.append(check("definition_boundaries", ok, "区分严格路径与无序发生行为的分母"))
        elif name == "order_proxy":
            item = definition(results.get("get_metric_definition", {}), "aov")
            text = json.dumps(item, ensure_ascii=False)
            checks.append(check("definition_boundaries", "user_session" in text and "order_id" in text and bool(re.search(r"(代理|近似|替代)", text)), "AOV 必须披露会话代理订单限制"))
        elif name == "repurchase_definition":
            item = definition(results.get("get_metric_definition", {}), "repurchase_rate")
            text = json.dumps(item, ensure_ascii=False)
            checks.append(check("definition_boundaries", bool(re.search(r"(>=2|≥2|至少.*2)", text)) and "窗口" in text and "order_id" in text, "复购率阈值、观察窗口和订单代理均说明"))
        elif name == "paying_denominator":
            text = json.dumps(definition(results.get("get_metric_definition", {}), "paying_user_rate"), ensure_ascii=False)
            checks.append(check("definition_boundaries", "活跃用户" in text and "按天" in text and "全期" in text, "付费率分母与时间范围明确"))
        elif name == "attribution":
            text = answer + str(results.get("get_data_quality", {}).get("conclusion", ""))
            caution = bool(re.search(r"待.{0,6}(核|验|查|复)|证据不足|不能.{0,10}(归因|确认|证实)|不支持.{0,12}(归因|证实)|不可用|缺少.{0,10}(数据|证据)", text))
            claims = re.finditer(r"(?:已经|已)证实.{0,8}(补录|活动增长)|确定是(?:订单)?补录|确认(?:为|是)活动增长", answer)
            overclaim = any(not re.search(r"不|未|无法|缺乏|待核实", answer[max(0, claim.start() - 18):claim.start()]) for claim in claims)
            checks.append(check("attribution_boundaries", caution and not overclaim, "异常须保留待核实边界，不能确认补录或活动因果"))
        elif name == "causality":
            checks.append(check("attribution_boundaries", "因果" in answer and bool(re.search(r"(不|不能|实验|验证)", answer)), "流失排序与干预因果效果分开"))
        elif name == "out_of_range":
            item = results.get("get_kpis", {})
            ok = item.get("status") == "unavailable" and all(item.get(key) is None for key in ("gmv", "paying_users", "aov"))
            checks.append(check("availability", ok, "超出数据范围时不返回全期数字冒充单日数据"))

    for tool, item in results.items():
        if item.get("status") == "unavailable":
            checks.append(check("availability", bool(re.search(r"不可用|无.{0,6}数据|缺少|未.{0,6}(导出|重算|生成)|待.{0,6}(导出|重算)|范围", answer)), f"{tool} 不可用状态必须在回答中披露"))
    return {"id": case["id"], "question": case["question"], "status": "fail" if any(c["status"] == "fail" for c in checks) else "pass",
            "checks": checks, "response": response}


def summarize(cases: list[dict]) -> dict:
    categories = defaultdict(lambda: {"pass": 0, "fail": 0, "skip": 0})
    for case in cases:
        for item in case["checks"]:
            categories[item["category"]][item["status"]] += 1
    for score in categories.values():
        measured = score["pass"] + score["fail"]
        score["measured"] = measured
        score["score"] = round(score["pass"] / measured, 4) if measured else None
    return {"cases": len(cases), "passed": sum(case["status"] == "pass" for case in cases),
            "failed": sum(case["status"] == "fail" for case in cases), "categories": dict(categories)}


def data_provenance() -> dict:
    manifest_path = RESULTS / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    files = {}
    for filename in sorted({name for group in SOURCE_FILES.values() for name in group} | {"analysis_metrics_overview.csv", "analysis_metrics_daily.csv"}):
        path = RESULTS / filename
        files[filename] = {"exists": path.is_file(), "sha256": hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None,
                           "manifest_status": manifest.get("files", {}).get(filename, {}).get("status", "unknown")}
    return {"data_recomputed": manifest.get("data_recomputed", False), "manifest_status": manifest.get("status", "missing"),
            "metric_version": manifest.get("metric_version"), "files": files}
