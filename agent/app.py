#!/usr/bin/env python
"""Read-only commerce diagnosis tools with explicit snapshot provenance."""
from __future__ import annotations
import calendar
import csv
import hashlib
import json
import math
import os
import re
import sys
from datetime import date as Date, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit
from urllib.request import ProxyHandler, Request, build_opener, urlopen

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import queries

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "reports" / "sql_outputs"
STATIC = ROOT / "agent" / "static"
DATE_KEYS = {"date", "start_date", "end_date"}
MAX_TOOL_ROUNDS = 3


def read_csv(name: str) -> list[dict[str, str]]:
    path = RESULTS / name
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def number(value: Any) -> float | int | None:
    if value in (None, "", "NULL"):
        return None
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value):
        return int(value)
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("non-finite numeric data")
    return int(parsed) if parsed.is_integer() else round(parsed, 4)


def rows_with_numbers(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    converted = []
    for row in rows:
        result = {}
        for key, value in row.items():
            if value in (None, "", "NULL"):
                result[key] = None
            elif re.fullmatch(r"-?\d+(?:\.\d+)?", str(value)):
                result[key] = number(value)
            else:
                result[key] = value
        converted.append(result)
    return converted


def read_manifest() -> dict[str, Any]:
    try:
        value = json.loads((RESULTS / "manifest.json").read_text(encoding="utf-8-sig"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def source(path: str, detail: str, **metadata: Any) -> dict[str, Any]:
    return {"path": path, "detail": detail, **metadata}


def dataset(name: str, required: set[str] | None = None) -> dict[str, Any]:
    manifest = read_manifest()
    files = manifest.get("files", {})
    entry = files.get(name, {}) if isinstance(files, dict) else {}
    if not isinstance(entry, dict):
        entry = {}
    declared = entry.get("status", manifest.get("status"))
    status = "snapshot" if entry and declared in {"snapshot", "current", "recomputed", "validated"} else "legacy_snapshot"
    metadata = {
        "generated_at": entry.get("generated_at", manifest.get("generated_at")),
        "metric_version": entry.get("metric_version", manifest.get("metric_version")),
        "status": status, "files": {name: entry},
    }
    warning = ""
    try:
        path = RESULTS / name
        if declared == "synthetic_fixture" or manifest.get("status") == "synthetic_fixture" or manifest.get("fixture_validation_only") or entry.get("fixture_validation_only"):
            raise ValueError("合成测试数据不能作为经营结论证据")
        if declared == "unavailable" or not path.is_file():
            raise ValueError("结构化结果文件尚未生成")
        if entry.get("sha256") and hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            raise ValueError("文件内容与 manifest 校验值不一致，需重新导出")
        rows = read_csv(name)
        if not rows:
            raise ValueError("结构化结果文件没有数据")
        if required and not required.issubset(rows[0]):
            raise ValueError("结构化结果缺少必要字段")
        rows = rows_with_numbers(rows)
    except (OSError, ValueError, csv.Error) as exc:
        status, rows, warning = "unavailable", [], str(exc)
    if status == "legacy_snapshot":
        warning = "历史快照：缺少已验证的导出版本，不能视作修复后重算结果。"
    metadata["status"] = status
    evidence = [source(f"reports/sql_outputs/{name}", "结构化结果快照", status=status,
                       generated_at=metadata["generated_at"], metric_version=metadata["metric_version"])] if rows else []
    return {"rows": rows, "status": status, "snapshot": metadata, "warning": warning, "evidence": evidence}


def validate_dates(date: str | None = None, start_date: str | None = None,
                   end_date: str | None = None) -> dict[str, str]:
    values = {k: v for k, v in {"date": date, "start_date": start_date, "end_date": end_date}.items() if v is not None}
    if date is not None and (start_date is not None or end_date is not None):
        raise ValueError("date 与 start_date/end_date 不能同时使用")
    if (start_date is None) != (end_date is None):
        raise ValueError("日期范围必须同时提供 start_date 和 end_date")
    for value in values.values():
        if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("日期必须是 YYYY-MM-DD 字符串")
        Date.fromisoformat(value)
    if start_date and end_date and start_date > end_date:
        raise ValueError("start_date 不能晚于 end_date")
    if start_date and end_date and (Date.fromisoformat(end_date) - Date.fromisoformat(start_date)).days > 3660:
        raise ValueError("日期范围不能超过十年")
    return values


def filter_daily(rows: list[dict[str, Any]], query: dict[str, str]) -> list[dict[str, Any]]:
    start = query.get("date", query.get("start_date", "0000-01-01"))
    end = query.get("date", query.get("end_date", "9999-12-31"))
    return [row for row in rows if start <= str(row.get("dt", row.get("date", ""))) <= end]


def envelope(data: dict[str, Any], query: dict[str, str]) -> dict[str, Any]:
    return {key: data[key] for key in ("status", "snapshot", "warning", "evidence")} | {"query": query}


def unavailable_scope(query: dict[str, str], reason: str) -> dict[str, Any]:
    return {"status": "unavailable", "query": query, "warning": reason,
            "snapshot": {"status": "unavailable", "generated_at": None, "metric_version": None, "files": {}},
            "evidence": []}


def get_funnel(date: str | None = None, start_date: str | None = None,
               end_date: str | None = None) -> dict[str, Any]:
    query = validate_dates(date, start_date, end_date)
    if query:
        return unavailable_scope(query, "严格漏斗只有全期结果，尚无指定日期范围的有序漏斗。") | {"strict_funnel": [], "unordered_overview": []}
    strict = dataset("analysis_funnel_user.csv", {"stage", "users"})
    unordered = dataset("analysis_funnel_overview.csv", {"stage", "users"})
    result = envelope(strict, query)
    result["evidence"] += unordered["evidence"]
    result["unordered_status"] = unordered["status"]
    result["snapshot"]["files"].update(unordered["snapshot"]["files"])
    if strict["status"] == "snapshot" and unordered["status"] != "snapshot":
        result["status"] = "legacy_snapshot" if unordered["rows"] else "unavailable"
    return result | {"strict_funnel": strict["rows"], "unordered_overview": unordered["rows"],
                     "interpretation": ["严格漏斗按 view → cart → purchase 的先后顺序逐步匹配。",
                                        "无序总览分别统计发生过各行为的用户；不能把无序人数当成严格路径人数。",
                                        "本项目用 user_session 近似订单，真实订单应使用 order_id。"]}


def get_kpis(date: str | None = None, start_date: str | None = None,
             end_date: str | None = None) -> dict[str, Any]:
    query = validate_dates(date, start_date, end_date)
    data = dataset("analysis_metrics_daily.csv" if query else "analysis_metrics_overview.csv",
                   {"dt", "gmv", "purchase_users", "orders"} if query else {"gmv", "paying_users", "orders"})
    result = envelope(data, query) | {"gmv": None, "paying_users": None, "aov": None,
                                     "arppu": None, "avg_frequency": None, "repurchase_rate": None, "daily": []}
    rows = filter_daily(data["rows"], query) if query else data["rows"]
    if not rows:
        result["status"] = "unavailable"
        result["warning"] = data["warning"] or "指定日期范围没有指标数据；不能使用全期值代替。"
        result["evidence"] = []
        return result
    if not query:
        row = rows[0]
        result.update(row)
        result["avg_frequency"] = round(row["orders"] / row["paying_users"], 4) if row.get("paying_users") else None
        return result
    result["daily"] = rows
    result["rate_interpretation"] = (
        "日指标中的 view_to_cart_rate、cart_to_purchase_rate、view_to_purchase_rate 是同日独立行为用户数的比值；"
        "分子用户不一定属于分母用户，因此可能超过 1（100%），不能解释为严格有序漏斗的转化概率。"
    )
    result["rate_warnings"] = [
        {"dt": row["dt"], "metric": metric, "value": row[metric],
         "explanation": "该无序同日用户比率超过 100%；应核对行为覆盖和口径，不能据此认定严格漏斗转化超过 100%。"}
        for row in rows
        for metric in ("view_to_cart_rate", "cart_to_purchase_rate", "view_to_purchase_rate")
        if isinstance(row.get(metric), (int, float)) and row[metric] > 1
    ]
    if query.get("date") or query.get("start_date") == query.get("end_date"):
        row = rows[0]
        result.update(row)
        result["paying_users"] = row.get("purchase_users")
        result["avg_frequency"] = round(row["orders"] / row["purchase_users"], 4) if row.get("purchase_users") else None
        result["unavailable_fields"] = ["repurchase_rate"]
    else:
        start, end = Date.fromisoformat(query["start_date"]), Date.fromisoformat(query["end_date"])
        expected = {(start + timedelta(days=n)).isoformat() for n in range((end - start).days + 1)}
        actual = {str(row.get("dt", row.get("date"))) for row in rows}
        missing = sorted(expected - actual)
        result["coverage"] = {"complete": not missing, "missing_dates": missing}
        result["covered_gmv"] = round(sum(float(row.get("gmv") or 0) for row in rows), 2)
        result["gmv"] = None if missing else result["covered_gmv"]
        result["events"] = None if missing else sum(int(row.get("events") or 0) for row in rows)
        result["unavailable_fields"] = ["total_users", "paying_users", "orders", "aov", "arppu", "avg_frequency", "repurchase_rate"]
        result["aggregation_note"] = "区间只汇总可加的 GMV 和事件数；用户、订单会话、复购与相关比率需要明细去重，不能把日值相加。"
        if missing:
            result["warning"] = "日期范围有缺失，仅展示已覆盖日期，区间总 GMV 不可用。"
    return result


DEFINITIONS = {
    "gmv": {"name": "GMV", "formula": "SUM(purchase.price)", "decomposition": "活跃用户 × 付费用户率 × 每位买家的平均订单数 × 客单价",
            "grain": "purchase event", "caveat": "purchase event 不是严格订单；所有因子须使用同一统计窗口。"},
    "aov": {"name": "AOV", "formula": "GMV / COUNT(DISTINCT purchase.user_session)", "grain": "近似订单",
            "caveat": "user_session 只是订单代理，不能替代 order_id。"},
    "paying_user_rate": {"name": "付费用户率", "formula": "购买用户 / 统计期活跃用户", "grain": "user",
                         "caveat": "按天和全期的分母不同，不能混用。"},
    "view_to_cart_rate": {"name": "浏览到加购转化率", "formula": "按定义的 cart users / view users", "grain": "user or session",
                          "caveat": "日指标使用无序同日独立行为用户数比值，分子不一定是分母的子集，可能超过 100%；不能当作严格有序漏斗转化概率。"},
    "cart_to_purchase_rate": {"name": "同日购买与加购用户比率", "formula": "purchase users / cart users", "grain": "daily user",
                              "caveat": "无序同日口径：购买用户不一定在当日加购，分子不一定是分母的子集，可能超过 1（100%）；不能当作严格有序漏斗转化概率。"},
    "view_to_purchase_rate": {"name": "同日购买与浏览用户比率", "formula": "purchase users / view users", "grain": "daily user",
                              "caveat": "无序同日口径：购买用户不一定在当日浏览，分子不一定是分母的子集，可能超过 1（100%）；不能当作严格有序漏斗转化概率。"},
    "repurchase_rate": {"name": "复购率", "formula": "购买过 >=2 个不同 session 的用户 / 购买用户", "grain": "user",
                        "caveat": "应优先替换为真实 order_id，并固定观察窗口。"},
    "avg_frequency": {"name": "平均购买频次", "formula": "订单数 / 购买用户", "grain": "user",
                      "caveat": "当前订单数使用 user_session 近似，窗口内去重，不能叠加日用户数。"},
}
METRIC_ALIASES = {"成交额": "gmv", "成交总额": "gmv", "客单价": "aov", "复购率": "repurchase_rate", "付费用户率": "paying_user_rate", "购买频次": "avg_frequency"}


def get_metric_definition(metric: str | None = None) -> dict[str, Any]:
    if metric is not None and not isinstance(metric, str):
        raise ValueError("metric 必须是字符串")
    key = (metric or "").strip().lower().replace(" ", "_")
    key = METRIC_ALIASES.get(key, key)
    if key and key not in DEFINITIONS:
        return {"status": "unavailable", "metric": key, "definition": None, "catalog": None,
                "warning": "未知指标，请查询指标目录。", "evidence": []}
    return {"status": "definition", "metric": key or "catalog", "definition": DEFINITIONS.get(key),
            "catalog": DEFINITIONS if not key else None,
            "evidence": [source("dashboard/metrics_dictionary.md", "指标定义与口径"), source("sql/08_metrics.sql", "指标计算 SQL")]}


def get_rfm(date: str | None = None, start_date: str | None = None,
            end_date: str | None = None) -> dict[str, Any]:
    query = validate_dates(date, start_date, end_date)
    if query:
        return unavailable_scope(query, "RFM 仅有全期分层快照，指定日期范围需要重新计算。") | {"segments": []}
    data = dataset("analysis_rfm_segment_summary.csv", {"user_segment"})
    return envelope(data, query) | {"segments": data["rows"]}


def get_churn_priority(date: str | None = None, start_date: str | None = None,
                       end_date: str | None = None) -> dict[str, Any]:
    query = validate_dates(date, start_date, end_date)
    if query:
        return unavailable_scope(query, "流失名单只对应模型的固定观察窗口，不能直接套用到指定日期。") | {"count": None, "sample": []}
    data = dataset("churn_high_risk_users.csv", {"monetary"})
    return envelope(data, query) | {"count": len(data["rows"]) if data["rows"] else None,
                                   "monetary_sum": round(sum(float(row.get("monetary") or 0) for row in data["rows"]), 2) if data["rows"] else None,
                                   "sample": data["rows"][:8],
                                   "caveat": "按流失风险与历史价值确定优先级；名单排序不是召回效果的因果证据，需实验验证。"}


def get_data_quality(date: str | None = None, start_date: str | None = None,
                     end_date: str | None = None) -> dict[str, Any]:
    query = validate_dates(date, start_date, end_date)
    data = dataset("analysis_data_quality_daily.csv", {"dt", "quality_status", "review_window"})
    rows = filter_daily(data["rows"], query)
    result = envelope(data, query) | {"daily_snapshot": rows, "assessment": "unavailable"}
    if query:
        start = Date.fromisoformat(query.get("date", query.get("start_date")))
        end = Date.fromisoformat(query.get("date", query.get("end_date")))
        expected = {(start + timedelta(days=n)).isoformat() for n in range((end - start).days + 1)}
        actual = {str(row["dt"]) for row in rows}
        missing = sorted(expected - actual)
        result["coverage"] = {"complete": not missing, "missing_dates": missing}
    if not rows:
        result.update(status="unavailable", evidence=[], conclusion="指定范围没有结构化质量证据，无法判断异常成因。补录只能是待验证假设。",
                      warning=data["warning"] or "指定日期范围没有质量数据。")
        return result
    flagged = [row for row in rows if row.get("quality_status") != "normal" or row.get("review_window") not in {None, "not_flagged", "normal"}]
    result["assessment"] = "manual_review" if flagged else "normal"
    result["flagged_dates"] = [row["dt"] for row in flagged]
    result["window"] = f"{rows[0]['dt']} to {rows[-1]['dt']}"
    result["conclusion"] = (f"所查范围有 {len(flagged)} 天被质量规则标记，购买事件缺失或尖峰待复核；补录、延迟写入或活动增长均需订单流水和采集日志核对，补录仍是待验证假设。"
                            if flagged else "所查范围未触发当前质量规则；这不等于已经证明数据完整，也不能据此确定活动的因果效果。")
    result["recommended_action"] = "对标记日期核对订单流水和采集日志；人工复核前不直接用异常单日 GMV/转化率推断经营增长。"
    if result.get("coverage", {}).get("missing_dates"):
        result["covered_assessment"] = result["assessment"]
        result["assessment"] = "incomplete"
        missing_text = "、".join(result["coverage"]["missing_dates"])
        result["warning"] = "所查日期范围的质量证据不完整。缺失日期：" + missing_text
        result["conclusion"] = (
            "质量证据不完整，不能判断整个查询范围正常。缺失日期：" + missing_text + "。"
            + (f"仅在已有数据日期发现 {len(flagged)} 天被质量规则标记，仍待复核。" if flagged else "仅已有数据日期未触发当前质量规则。")
            + "缺失日期不能从已有日期推断；补录仍是待验证假设。"
        )
    return result


def query_sql(sql: str, **dates) -> dict:
    query = validate_dates(**dates)
    table, statement = queries.validated_sql(sql)
    filename, fields = queries.TABLES[table]
    if query and "dt" not in fields.split():
        raise ValueError("品牌和分层表仅支持全期，无法按指定日期筛选")
    data = dataset(filename, set(fields.split()))
    metadata = data["snapshot"]["files"][filename]
    if data["status"] != "snapshot" or not metadata.get("sha256"):
        return unavailable_scope(query, "查询需要通过哈希校验的当前快照") | {"rows": []}
    rows = filter_daily(data["rows"], query) if query else data["rows"]
    if query:
        start = Date.fromisoformat(query.get("date") or query["start_date"])
        end = Date.fromisoformat(query.get("date") or query["end_date"])
        if len({row["dt"] for row in rows}) != (end - start).days + 1:
            return unavailable_scope(query, "所选时间缺少数据，无法完成查询") | {"rows": []}
    records = queries.execute(statement, table, rows)
    result = envelope(data, query) | {"sql": statement, "table": table, "rows": records}
    if not records or all(value is None for row in records for value in row.values()):
        result.update(status="unavailable", warning="查询条件下没有匹配数据。")
    return result


TOOLS = {name: (lambda args, fn=fn: fn(**args)) for name, fn in {
    "get_kpis": get_kpis, "get_funnel": get_funnel, "get_metric_definition": get_metric_definition,
    "get_rfm": get_rfm, "get_churn_priority": get_churn_priority, "get_data_quality": get_data_quality,
    "query_sql": query_sql,
}.items()}


def validate_tool_args(name: str, args: Any) -> dict[str, Any]:
    if name not in TOOLS:
        raise ValueError("unknown tool")
    if not isinstance(args, dict):
        raise ValueError("工具参数必须是 JSON 对象")
    if name == "query_sql":
        if not isinstance(args.get("sql"), str) or set(args) - (DATE_KEYS | {"sql"}):
            raise ValueError("请提供一条只读 SQL")
        return {"sql": args["sql"], **validate_dates(**{k: v for k, v in args.items() if k != "sql"})}
    allowed = {"metric"} if name == "get_metric_definition" else DATE_KEYS
    if set(args) - allowed:
        raise ValueError("工具参数包含未支持的字段")
    if any(value is None for value in args.values()):
        raise ValueError("可选参数应省略，不能显式传入 null")
    if name == "get_metric_definition":
        if "metric" in args and (not isinstance(args["metric"], str) or len(args["metric"]) > 80):
            raise ValueError("metric 必须是长度不超过 80 的字符串")
        return args
    return validate_dates(**args)


def dispatch_tool(name: str, args: Any) -> dict[str, Any]:
    validated = validate_tool_args(name, args)
    return TOOLS[name](validated)


def data_year() -> tuple[int, str]:
    manifest = read_manifest()
    date_range = manifest.get("date_range", {})
    start = date_range.get("start") if isinstance(date_range, dict) else None
    if isinstance(start, str) and re.match(r"\d{4}-", start):
        return int(start[:4]), "未给年份，按当前快照的年份补全。"
    for name in ("analysis_metrics_daily.csv", "analysis_data_quality_daily.csv"):
        try:
            rows = read_csv(name)
            if rows and re.match(r"\d{4}-", str(rows[0].get("dt", ""))):
                return int(rows[0]["dt"][:4]), "未给年份，按当前数据年份补全。"
        except (OSError, ValueError, csv.Error):
            pass
    return 2019, "未给年份，按本项目 2019 年数据集补全；当前快照尚未提供日期元数据。"


def extract_date_args(question: str) -> dict[str, str]:
    text = re.sub(r"\s+", "", question)
    text = text.replace("年", "-").replace("月", "-").replace("日", "").replace("号", "").replace("/", "-")
    matches = list(re.finditer(r"(?<!\d)(?:(\d{4})-)?(\d{1,2})-(\d{1,2})(?!\d)", text))
    if not matches:
        month = re.search(r"(?:(\d{4})年)?(\d{1,2})月(?!\s*\d)", question)
        if month:
            year = int(month[1]) if month[1] else data_year()[0]
            m = int(month[2])
            return validate_dates(start_date=Date(year, m, 1).isoformat(),
                                  end_date=Date(year, m, calendar.monthrange(year, m)[1]).isoformat())
        return {}
    default_year, _ = data_year()
    if len(matches) > 2:
        raise ValueError("目前一次支持一个日期或一个起止日期范围")
    first_year = int(matches[0][1]) if matches[0][1] else default_year
    dates = [Date(int(m[1]) if m[1] else first_year, int(m[2]), int(m[3])).isoformat() for m in matches]
    if len(dates) == 1:
        suffix = text[matches[0].end():]
        abbreviated = re.match(r"(?:至|到|和|与|、|~|～|—|–|-)(\d{1,2})(?!\d)", suffix)
        if abbreviated:
            begin = Date.fromisoformat(dates[0])
            dates.append(Date(begin.year, begin.month, int(abbreviated[1])).isoformat())
    if len(dates) == 2 and re.search(r"对比|比较|分别|相差", question):
        dates.sort()
    return validate_dates(date=dates[0]) if len(dates) == 1 else validate_dates(start_date=dates[0], end_date=dates[1])


def choose_tools(question: str) -> list[str]:
    text = re.sub(r"\s+", "", question.lower().replace(",", ""))
    selected = []
    if any(word in text for word in ("gmv", "aov", "arppu", "成交", "客单", "指标", "kpi", "暴涨", "尖峰", "收入", "活跃", "付费", "频次", "复购")):
        selected.append("get_kpis")
    if any(word in text for word in ("漏斗", "浏览", "加购", "购买", "转化", "4729", "7096", "买家数")):
        selected.append("get_funnel")
    if any(word in text for word in ("口径", "定义", "公式", "拆解", "分解", "拆分", "aov", "复购率", "分母", "订单", "频次")):
        selected.append("get_metric_definition")
    if any(word in text for word in ("rfm", "高价值", "分层", "二八")):
        selected.append("get_rfm")
    if any(word in text for word in ("流失", "召回", "高风险")):
        selected.append("get_churn_priority")
    if any(word in text for word in ("异常", "补录", "暴涨", "暴增", "激增", "突增", "大涨", "波动", "峰值", "尖峰", "数据质量", "采集", "零成交", "0单", "断流", "缺失", "归因", "活动增长", "正常")):
        selected.append("get_data_quality")
    elif re.search(r"\d{1,2}\s*(?:月|/|-)\s*\d{1,2}", text) and any(word in text for word in ("怎么回事", "发生了什么", "原因", "为什么")):
        selected.append("get_data_quality")
    return list(dict.fromkeys(selected))


def metric_from_question(question: str) -> dict[str, str]:
    text = question.lower()
    if re.search("gmv|成交额", text) and re.search("拆解|分解|拆分", text):
        return {"metric": "gmv"}
    for metric in ("cart_to_purchase_rate", "view_to_purchase_rate", "view_to_cart_rate"):
        if metric in text:
            return {"metric": metric}
    for words, metric in [(("客单", "aov"), "aov"), (("复购率",), "repurchase_rate"),
                          (("付费用户率", "付费率"), "paying_user_rate"), (("频次",), "avg_frequency"), (("gmv", "拆解"), "gmv")]:
        if any(word in text for word in words):
            return {"metric": metric}
    return {}


def merge_evidence(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    found = {}
    for item in results:
        for evidence in item["result"].get("evidence", []):
            found[evidence["path"]] = evidence
    return list(found.values())


def format_number(value: Any) -> str:
    if value is None:
        return "不可用"
    if isinstance(value, float):
        return f"{value:,.2f}".rstrip("0").rstrip(".")
    return f"{value:,}" if isinstance(value, int) else str(value)


def summarize_result(name: str, result: dict[str, Any]) -> str:
    if result.get("status") == "unavailable":
        return f"{name}：数据不可用。{result.get('warning', '')} {result.get('conclusion', '')}".strip()
    prefix = "历史快照（尚未验证为修复后结果）：" if result.get("status") == "legacy_snapshot" else ""
    if name == "get_kpis":
        text = (f"GMV {format_number(result.get('gmv'))}，购买用户 {format_number(result.get('paying_users'))}，"
                f"客单价 {format_number(result.get('aov'))}，ARPPU {format_number(result.get('arppu'))}。")
        rate_note = " " + result["rate_interpretation"] if result.get("rate_warnings") else ""
        return prefix + text + result.get("aggregation_note", "") + rate_note + (" " + result["warning"] if result.get("warning") else "")
    if name == "get_funnel":
        strict = next((row["users"] for row in result["strict_funnel"] if row["stage"] == "purchase_after_cart"), None)
        unordered = next((row["users"] for row in result["unordered_overview"] if row["stage"] == "purchase"), None)
        stages = {row["stage"]: row["users"] for row in result["strict_funnel"]}
        views, carts = stages.get("view"), stages.get("cart_after_view")
        rate = f"{carts / views:.2%}" if views and carts is not None else "不可用"
        return prefix + (f"严格漏斗中浏览 {format_number(views)} 人，浏览后加购 {format_number(carts)} 人，"
                         f"加购后购买 {format_number(strict)} 人。浏览到加购转化率 {rate}。"
                         f"无序购买用户 {format_number(unordered)} 人。严格漏斗按时间匹配，两个口径的分母不能混用。")
    if name == "get_data_quality":
        return prefix + result["conclusion"]
    if name == "get_metric_definition":
        definitions = [result["definition"]] if result.get("definition") else list((result.get("catalog") or {}).values())
        return "\n".join(f"{d['name']} = {d['formula']}。{d.get('decomposition', '')}。{d['caveat']}".replace("。。", "。") for d in definitions)
    if name == "get_rfm":
        segments = sorted(result["segments"], key=lambda row: row["segment_monetary"], reverse=True)
        return prefix + "\n".join(f"{row['user_segment']} {row['users']:,} 人，消费 {row['segment_monetary']:,.2f}，"
                                   f"占比 {row['monetary_ratio']:.2%}。" for row in segments)
    if name == "get_churn_priority":
        return prefix + (f"当前高风险名单共 {format_number(result['count'])} 位用户，"
                         f"历史消费总额 {format_number(result['monetary_sum'])}。{result['caveat']}")
    if name == "query_sql":
        labels = {"dt": "日期", "brand": "品牌", "view_users": "浏览人数", "purchase_users": "购买人数",
                  "month": "月份", "total_gmv": "月度 GMV", "gmv": "GMV", "view_to_purchase_rate": "浏览购买人数比"}
        title = "全期头部品牌样本" if result["table"] == "brands" else "查询结果"
        lines = ["，".join(f"{labels.get(key, key)} {format_number(value)}" for key, value in row.items())
                 for row in result["rows"]]
        return title + "\n" + "\n".join(lines)
    return "没有可用证据。"


def clarification(question):
    if re.search(r"同比|去年|环比", question):
        return "当前快照未提供该对照口径，请明确要比较的两个日期。"
    if re.search(r"退款|退货|利润|物流|广告费|投放成本", question):
        return "当前快照缺少该业务指标，无法据此计算。可查询成交金额、购买用户和转化漏斗。"
    if re.search(r"上周|上个月|本周|昨天|今天|前一天|昨日|最近|上月|本月|上星期|近\d+天", question):
        return "请提供具体的基准日期或起止日期，当前数据覆盖 2019 年 10 月至 11 月。"
    return ""


def deterministic_answer(question: str) -> dict[str, Any]:
    try:
        query = extract_date_args(question)
    except ValueError as exc:
        return {"answer": f"日期无效：{exc}。请使用有效的 YYYY-MM-DD 日期或起止范围。", "mode": "deterministic",
                "query": {}, "tool_trace": [], "evidence": [], "results": [], "input_error": "invalid_date"}
    reason = clarification(question)
    sql = queries.suggested_sql(question, query)
    names = ["query_sql"] if sql else choose_tools(question)
    unsupported = re.search(r"品牌|高于|低于|大于|小于|超过|各天|每天的", question) and not sql
    if reason or not names or unsupported:
        return {"answer": reason or "当前问题无法用现有规则查询，请说明指标和日期，或启用模型进行自定义汇总查询。",
                "mode": "deterministic", "query": query, "tool_trace": [], "results": [], "evidence": [],
                "input_error": "clarification_required"}
    results = []
    for name in names:
        args = metric_from_question(question) if name == "get_metric_definition" else query
        if name == "query_sql":
            args = {"sql": sql, **query}
        try:
            result = dispatch_tool(name, args)
        except ValueError as exc:
            result = unavailable_scope(query, str(exc))
        results.append({"tool": name, "arguments": args, "result": result})
    parts = []
    if query:
        parts.append("查询范围：" + (query.get("date") or f"{query['start_date']} 至 {query['end_date']}") + "。")
        if not re.search(r"\d{4}[-/年]", question):
            parts.append(data_year()[1])
    elif "get_kpis" in names:
        window = read_manifest().get("date_range") or {}
        if window.get("start") and window.get("end"):
            parts.append(f"数据范围为 {window['start']} 至 {window['end']}。")
    parts.extend(summarize_result(item["tool"], item["result"]) for item in results)
    return {"answer": "\n\n".join(parts), "mode": "deterministic", "query": query,
            "tool_trace": names, "evidence": merge_evidence(results), "results": results}


def tool_schemas() -> list[dict[str, Any]]:
    descriptions = {
        "get_kpis": "查询全期、单日、日期范围的 GMV、购买用户、AOV、ARPPU。区间只加总金额和事件数。",
        "get_metric_definition": "查询指标定义、计算公式、分母或订单代理限制。",
        "get_funnel": "查询全期严格有序转化漏斗各阶段，以及无序购买人数。",
        "get_rfm": "查询全期 RFM 用户分层、消费金额和贡献比例。",
        "get_churn_priority": "查询流失高风险名单人数及历史消费总额。",
        "get_data_quality": "核查异常增长、零成交、补录假设及数据质量复核窗口。",
        "query_sql": queries.DESCRIPTION,
    }
    schemas = []
    for name, description in descriptions.items():
        properties = {}
        if name == "query_sql":
            properties["sql"] = {"type": "string", "maxLength": 2000}
        elif name == "get_metric_definition":
            properties["metric"] = {"type": "string", "enum": list(DEFINITIONS)}
        params = {"type": "object", "properties": properties, "additionalProperties": False}
        if name == "query_sql":
            params["required"] = ["sql"]
        schemas.append({"type": "function", "function": {"name": name, "description": description, "parameters": params}})
    return schemas


def call_llm(url: str, key: str, payload: dict[str, Any]) -> dict[str, Any]:
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    request = Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    local = urlsplit(url).hostname in {"127.0.0.1", "localhost", "::1"}
    send = build_opener(ProxyHandler({})).open if local else urlopen
    with send(request, timeout=150) as response:
        return json.loads(response.read().decode("utf-8"))


def llm_fallback(question: str, reason: str, error: str | None = None) -> dict[str, Any]:
    result = deterministic_answer(question)
    result["fallback_reason"] = reason
    if error:
        result["llm_error"] = error
    return result


def has_relevant_evidence(question: str, query: dict[str, str], results: list[dict[str, Any]]) -> bool:
    """A definition or a different date must not authorize an unsupported data answer."""
    selected = choose_tools(question)
    text = re.sub(r"\s+", "", question.lower())
    concept_request = any(word in text for word in (
        "定义", "口径", "公式", "拆解", "分母", "含义", "是什么意思", "怎么计算", "如何计算", "怎么算",
    ))
    value_request = any(word in text for word in (
        "多少", "数值", "金额", "查询", "查看", "展示", "统计", "趋势", "表现", "具体值", "实际值",
    ))
    if queries.suggested_sql(question, query):
        required = {"query_sql"}
    elif "get_data_quality" in selected:
        required = {"get_data_quality"}
    elif "get_funnel" in selected and "漏斗" in text:
        required = {"get_funnel"}
    elif "get_metric_definition" in selected and concept_request and not value_request:
        required = {"get_metric_definition"}
    elif "get_churn_priority" in selected:
        required = {"get_churn_priority"}
    elif "get_kpis" in selected:
        required = {"get_kpis"}
    else:
        required = set(selected) - {"get_metric_definition"}
        if not required:
            required = {"query_sql"}
    if queries.is_exploratory(question) and "get_data_quality" not in selected:
        required.add("query_sql")
    for item in results:
        result = item["result"]
        if item["tool"] not in required or not result.get("evidence") or result.get("status") == "unavailable":
            continue
        if item["tool"] == "query_sql":
            expected = queries.suggested_sql(question, query)
            if expected:
                reference = query_sql(expected, **query)
                if result["rows"] != reference["rows"] or result["table"] != reference["table"]:
                    continue
        if item["tool"] == "get_metric_definition" or result.get("query", {}) == query:
            return True
    return False


def valid_claims(answer, results):
    """Reject unsupported numeric literals, including known KPIs assigned to another field."""
    numbers = set()
    def collect(value):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            numbers.add(value)
        elif isinstance(value, dict):
            for key, child in value.items():
                if key not in {"sample", "snapshot", "evidence"}:
                    collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    for item in results:
        collect(item["result"])
    clean = re.sub(r"\d{4}[-年/]\d{1,2}[-月/]\d{1,2}日?|\d{1,2}月\d{1,2}日", "", answer.replace(",", ""))
    for value, percent in re.findall(r"(?<![\w.])(\d+(?:\.\d+)?)(%?)", clean, re.ASCII):
        actual = float(value)
        if actual in (0, 1, 2, 3) and not percent:
            continue
        if not any(math.isclose(actual, n * (100 if percent else 1), abs_tol=.0051) for n in numbers):
            return False
    kpis = [item["result"] for item in results if item["tool"] == "get_kpis"]
    if len(kpis) == 1:
        for label, key in (("GMV", "gmv"), ("客单价|AOV", "aov"), ("ARPPU", "arppu"),
                           ("购买用户数?|付费用户数?", "paying_users")):
            for match in re.finditer(rf"(?:{label})[\s为是约共:：¥￥*]*([0-9]+(?:\.[0-9]+)?)", clean, re.I):
                expected = kpis[0].get(key)
                if expected is None or not math.isclose(float(match[1]), expected, abs_tol=.005):
                    return False
    return True


def model_configured() -> bool:
    url = os.getenv("AGENT_LLM_URL", "")
    try:
        parsed = urlsplit(url)
        return bool(parsed.scheme in {"http", "https"} and parsed.hostname
                    and (os.getenv("AGENT_API_KEY") or parsed.hostname in {"localhost", "127.0.0.1", "::1"}))
    except ValueError:
        return False


def llm_answer(question: str) -> dict[str, Any] | None:
    if not model_configured():
        return None
    if clarification(question):
        return llm_fallback(question, "clarification_required")
    try:
        query = extract_date_args(question)
    except ValueError:
        return llm_fallback(question, "invalid_tool_arguments")
    from agent.workflow import investigate
    return investigate(question, query)


def dashboard() -> dict[str, Any]:
    results = [{"tool": name, "result": dispatch_tool(name, {})} for name in ("get_kpis", "get_funnel")]
    return {"results": results, "evidence": merge_evidence(results), "manifest": read_manifest()}


def evidence_allowed(target: Path) -> bool:
    if target.parent == RESULTS.resolve():
        return target.suffix in {".csv", ".json"} and (target.name.startswith("analysis_") or target.name in {"manifest.json", "churn_high_risk_users.csv"})
    allowed = {ROOT / "dashboard" / "metrics_dictionary.md", ROOT / "reports" / "final_report.md"}
    return target in {path.resolve() for path in allowed} or (target.parent == (ROOT / "sql").resolve() and target.suffix == ".sql")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def send_json(self, value: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = unquote(urlsplit(self.path).path)
        if path == "/api/health":
            self.send_json({"ok": True, "llm_enabled": model_configured(),
                            "snapshot_status": read_manifest().get("status", "legacy_snapshot")})
            return
        if path == "/api/dashboard":
            self.send_json(dashboard())
            return
        if path.startswith("/evidence/"):
            target = (ROOT / path.removeprefix("/evidence/")).resolve()
            if ROOT not in target.parents or not evidence_allowed(target) or not target.is_file():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
        else:
            target = (STATIC / ("index.html" if path in {"/", ""} else path.lstrip("/"))).resolve()
            if STATIC not in target.parents or not target.is_file():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
        body = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8" if target.suffix == ".html" else "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        if self.path not in {"/api/ask", "/api/preview"}:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 16384:
                raise ValueError("请求体长度无效")
            body = json.loads(self.rfile.read(size).decode("utf-8"))
            if not isinstance(body, dict) or set(body) != {"question"} or not isinstance(body["question"], str):
                raise ValueError("请求仅接受字符串 question")
            question = body["question"].strip()
            if not question or len(question) > 4000:
                raise ValueError("question 必须为 1–4000 字符")
            if self.path == "/api/preview":
                from agent.briefs import preview
                self.send_json(preview(question))
                return
            from agent.plan_cache import web_plans
            self.send_json(web_plans.answer(question))
        except (ValueError, UnicodeDecodeError) as exc:
            self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self.send_json({"error": type(exc).__name__}, HTTPStatus.INTERNAL_SERVER_ERROR)

def main() -> None:
    from agent.config import load_provider
    load_provider()
    host, port = os.environ.get("AGENT_HOST", "127.0.0.1"), int(os.environ.get("AGENT_PORT", "8787"))
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"E-commerce diagnosis agent: http://{host}:{port}")
    server.serve_forever()

if __name__ == "__main__":
    main()
