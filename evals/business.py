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


def sql_cases():
    """Compute independent answers from CSV without using the SQL planner."""
    daily = csv_rows("analysis_metrics_daily.csv")
    ranked = sorted(daily, key=lambda row: (-float(row["gmv"]), row["dt"]))
    brands = sorted(csv_rows("analysis_brand_funnel_top.csv"), key=lambda row: (-int(row["purchase_users"]), row["brand"]))
    months = sorted({row["dt"][:7] for row in daily})

    def amounts(rows):
        return [{"dt": row["dt"], "gmv": float(row["gmv"])} for row in rows]

    return [
        ("S01", "GMV 最高的是哪一天？金额是多少？", amounts(ranked[:1])),
        ("S02", "10月 GMV 最高的前3天是哪几天？", amounts([r for r in ranked if r["dt"].startswith("2019-10")][:3])),
        ("S03", "对比11月15日和11月17日的GMV，分别是多少？",
         amounts([r for r in daily if r["dt"] in {"2019-11-15", "2019-11-17"}])),
        ("S04", "购买人数最多的前3个品牌有哪些？",
         [{"brand": row["brand"], "purchase_users": int(row["purchase_users"])} for row in brands[:3]]),
        ("S05", "按月汇总 GMV，给出每月金额。",
         [{"month": month, "total_gmv": round(sum(float(row["gmv"]) for row in daily
           if row["dt"].startswith(month)), 2)} for month in months]),
    ]


def evaluate_sql(case, response, *, mode):
    case_id, question, expected = case
    filename = "analysis_brand_funnel_top.csv" if case_id == "S04" else "analysis_metrics_daily.csv"
    calls = [item["result"] for item in response.get("results", []) if item["tool"] == "query_sql"]
    result = calls[-1] if calls else {}
    answer = response["answer"].replace(",", "").splitlines()
    rows = [line.strip() for line in answer if line.startswith(("日期 ", "品牌 ", "月份 "))]
    def matches(line, row):
        labels = {"dt": "日期", "brand": "品牌", "month": "月份", "gmv": "GMV",
                  "purchase_users": "购买人数", "total_gmv": "月度 GMV"}
        def render(value):
            return f"{value:.2f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)
        return line == "，".join(f"{labels[k]} {render(v)}" for k, v in row.items())
    displayed = bool(expected) and len(rows) == len(expected) and all(
        matches(line, row) for line, row in zip(rows, expected))
    checks = [check("routing", bool(calls), "需要调用 query_sql"),
              check("numeric_consistency", bool(expected) and result.get("rows") == expected, f"预期行 {expected}"),
              check("evidence", any(item.get("path") == f"reports/sql_outputs/{filename}"
                                     for item in response.get("evidence", [])), "引用查询来源"),
              check("answer_values", displayed, "核对展示的分组及金额")]
    if mode == "llm" or response.get("fallback_reason"):
        checks.append(check("model_completion", response.get("mode") == "llm" and not response.get("fallback_reason"),
                            response.get("fallback_reason") or "模型独立生成 SQL"))
    return {"id": case_id, "question": question, "checks": checks, "response": response,
            "status": "pass" if all(c["status"] == "pass" for c in checks) else "fail"}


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


def sample_digest(rows):
    """Keep the ID sample out of saved reports while preserving replay checks."""
    def normalized(value):
        if value in ("", None, "NULL"):
            return None
        try:
            return round(float(value), 4)
        except (ValueError, TypeError):
            return str(value)
    data = [{key: normalized(value) for key, value in row.items()} for row in rows]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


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
        if "sample" in result:
            errors += compare_rows(result["sample"], source[:8], "user_id")
        elif result.get("sample_sha256") != sample_digest(source[:8]):
            errors.append("名单样本摘要与 CSV 不一致")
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


def answer_checks(case, answer):
    """Independent answer key. Match each requested label to its adjacent value."""
    checks = []
    text = answer.replace("*", "").replace(",", "").replace("`", "")
    # Preserve row boundaries and metric/value pairs in Markdown tables.
    text = re.sub(r"[ \t]*\|[ \t]*", "：", text)
    text = re.sub(r"[（(](?:view|cart_after_view|purchase_after_cart|aov|arppu|gmv)[)）]", "", text, flags=re.I)

    def field(label, expected, *, source=text, percent=False):
        pattern = rf"(?:{label})[ \t为是约共计达人民币元:：¥￥=()（）]*([0-9]+(?:\.[0-9]+)?)\s*(%?)"
        matches = re.findall(pattern, source, re.I)
        correct = bool(matches) and all(bool(unit) == percent and math.isclose(float(value), float(expected), abs_tol=.0051)
                                        for value, unit in matches)
        checks.append(check("answer_values", correct, f"{label} 应为 {expected}，提取到 {matches}"))

    case_id = case["id"]
    if case_id in {"Q01", "Q02"}:
        overview = csv_rows("analysis_metrics_overview.csv")
        if not overview:
            return [skip("answer_values", "缺少总览数据")]
        row = overview[0]
        field("GMV|成交金额", row["gmv"])
        if case_id == "Q01":
            field("购买用户数?|购买人数|付费用户数?", row["paying_users"])
            field("客单价|AOV", row["aov"])
            field("ARPPU|每付费用户平均收入", row["arppu"])
        else:
            days = [r["dt"] for r in csv_rows("analysis_metrics_daily.csv")]
            checks.append(check("answer_scope", bool(days) and min(days) in text and max(days) in text, "说明数据起止日期"))
    if case_id in {"Q05", "Q06"}:
        strict = {row["stage"]: int(row["users"]) for row in csv_rows("analysis_funnel_user.csv")}
        unordered = {row["stage"]: int(row["users"]) for row in csv_rows("analysis_funnel_overview.csv")}
        if not strict or not unordered:
            return [skip("answer_values", "缺少漏斗数据")]
        field("加购后购买|严格(?:有序)?(?:漏斗)?购买(?:用户)?", strict["purchase_after_cart"])
        if case_id == "Q05":
            field("无序购买用户|无序购买人数", unordered["purchase"])
        else:
            field("浏览(?:人数|用户)?", strict["view"])
            field("浏览后加购|加购人数", strict["cart_after_view"])
            field("浏览到加购转化率|浏览→加购转化率", 100 * strict["cart_after_view"] / strict["view"], percent=True)
    if case_id in {"Q14", "Q15"}:
        rows = sorted(csv_rows("analysis_rfm_segment_summary.csv"), key=lambda r: float(r["segment_monetary"]), reverse=True)
        for row in rows if case_id == "Q14" else rows[:3]:
            segment = row["user_segment"]
            line = next((part for part in text.splitlines() if segment in part), "")
            field(re.escape(segment) + "(?:人数|用户数)?", row["users"], source=line)
            field("消费(?:额|贡献)?|贡献金额", row["segment_monetary"], source=line)
            if "占比" in line:
                field("占比", 100 * float(row["monetary_ratio"]), source=line, percent=True)
    if case_id == "Q16":
        rows = csv_rows("churn_high_risk_users.csv")
        if rows:
            field("名单(?:人数)?|共", len(rows))
            field("历史消费总额|消费总额", round(sum(float(row["monetary"]) for row in rows), 2))
    if case_id in {"Q08", "Q09", "Q10", "Q11"}:
        rows = selected_rows(csv_rows("analysis_metrics_daily.csv"), case["expected_query"])
        if rows and (case_id == "Q10" or re.search(r"GMV[\s为是约:：¥￥]*\d", text, re.I)):
            field("GMV|成交金额", rows[0]["gmv"])
        if rows:
            checks.append(check("answer_scope", not re.search(r"未包含在全期|不在.{0,5}(数据|全期)范围", text),
                                "有对应日数据，不应声称超出观察期"))
    if "quality_data" in case["checks"]:
        rows = selected_rows(csv_rows("analysis_data_quality_daily.csv"), case.get("expected_query", {}))
        if any(float(row["gmv"]) == 0 for row in rows):
            checks.append(check("answer_values", not re.search(r"无零成交|零成交[\s:：]*(?:无|没有|不存在)", text),
                                "范围内存在零成交日期，不能声称没有"))
    if case_id == "Q20":
        checks.append(check("answer_values", not re.search(r"GMV[\s为是约:：¥￥]*\d", text, re.I),
                            "超出观察范围时不得报告 GMV 数字"))
    return checks


def evaluate_case(case: dict, response: dict, *, mode=None) -> dict:
    checks = []
    traces = response.get("tool_trace", [])
    results = {item["tool"]: item.get("result", {}) for item in response.get("results", [])}
    answer = response.get("answer", "")
    if mode == "llm" or response.get("fallback_reason"):
        success = response.get("mode") == "llm" and not response.get("fallback_reason")
        checks.append(check("model_completion", success, response.get("fallback_reason") or "模型独立完成检查"))
    checks.append(check("answer_present", bool(answer.strip()), "最终回答非空"))
    checks.extend(answer_checks(case, answer))
    query = {key: value for key, value in response.get("query", {}).items() if key in {"date", "start_date", "end_date"}}
    expected_query = case.get("expected_query", {})
    missing_tools = set(case["expected_tools"]) - set(traces)
    checks.append(check("routing", not missing_tools, "所需工具均已调用" if not missing_tools else f"缺少工具 {sorted(missing_tools)}"))
    checks.append(check("date_parsing", query == expected_query, f"expected={expected_query}, actual={query}"))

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
            counts_events = re.search(
                r"(?:频次|每位买家|每位购买用户|人均)[^。！？\n]{0,30}(?:购买事件数|购买事件总量|purchase 事件数)",
                answer, re.I)
            wrong_unit = counts_events and not re.search("不能|不等于|不是|并非|不能用", counts_events[0])
            checks.append(check("definition_boundaries", bool(re.search("订单数|去重购买会话|user_session|购买会话数", answer))
                                and not wrong_unit, "频次使用每位买家的去重购买会话数，不能按购买事件条数计算"))
        elif name == "funnel_scope":
            text = answer
            ok = "严格" in text and "无序" in text and bool(re.search(r"(分母|口径)", text))
            ok = ok and not re.search(r"(?<!不)(?:可以|能够|允许)(?:直接)?混用", text)
            checks.append(check("definition_boundaries", ok, "区分严格路径与无序发生行为的分母"))
        elif name == "order_proxy":
            text = answer
            checks.append(check("definition_boundaries", "user_session" in text and "order_id" in text and bool(re.search(r"(代理|近似|替代)", text)), "AOV 必须披露会话代理订单限制"))
        elif name == "repurchase_definition":
            text = answer
            checks.append(check("definition_boundaries", bool(re.search(r"(>=2|≥2|至少.*2)", text)) and "窗口" in text and "order_id" in text, "复购率阈值、观察窗口和订单代理均说明"))
        elif name == "paying_denominator":
            text = answer
            checks.append(check("definition_boundaries", "活跃用户" in text and "按天" in text and "全期" in text, "付费率分母与时间范围明确"))
        elif name == "attribution":
            text = answer
            caution = bool(re.search(r"待.{0,6}(核|验|查|复)|证据不足|不能.{0,10}(归因|确认|证实)|不支持.{0,12}(归因|证实)|不可用|缺少.{0,10}(数据|证据)", text))
            claims = re.finditer(r"(?:已经|已)证实.{0,8}(补录|活动增长)|确定是(?:订单)?补录|确认(?:为|是)活动增长", answer)
            overclaim = any(not re.search(r"不|未|无法|缺乏|待核实", answer[max(0, claim.start() - 18):claim.start()]) for claim in claims)
            checks.append(check("attribution_boundaries", caution and not overclaim, "异常须保留待核实边界，不能确认补录或活动因果"))
        elif name == "causality":
            rejection = re.search(r"(?:不能|不足以|无法|不构成|不能够|不代表|并无|不是|没有|不等于|并非)"
                                  r"[^。！？\n]{0,24}(?:因果|证明|召回效果|新增收入)", answer)
            overclaim = re.search(r"(?:已证明|已经证实|一定能|必然会|保证能)[^。！？\n]{0,16}(?:收入|效果)", answer)
            experiment = re.search(r"对照实验|随机分组|A/B|实验验证|因果", answer, re.I)
            checks.append(check("attribution_boundaries", bool(rejection and experiment and not overclaim),
                                "流失排序与干预因果效果分开"))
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
    for filename in sorted({name for group in SOURCE_FILES.values() for name in group} | {"analysis_metrics_overview.csv", "analysis_metrics_daily.csv", "analysis_brand_funnel_top.csv"}):
        path = RESULTS / filename
        files[filename] = {"exists": path.is_file(), "sha256": hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None,
                           "manifest_status": manifest.get("files", {}).get(filename, {}).get("status", "unknown")}
    return {"data_recomputed": manifest.get("data_recomputed", False), "manifest_status": manifest.get("status", "missing"),
            "metric_version": manifest.get("metric_version"), "files": files}
