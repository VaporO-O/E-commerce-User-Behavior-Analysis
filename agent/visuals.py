"""Small chart specifications made only from validated aggregate tool results."""
import math

from agent.dynamic import LABELS

METRICS = {
    "gmv": "GMV", "total_gmv": "GMV", "orders": "订单数", "aov": "客单价",
    "dau": "活跃人数", "active_users": "活跃人数", "purchase_users": "购买人数",
    "view_users": "浏览人数", "cart_users": "加购人数", "purchase_events": "购买事件数",
    "events": "事件数", "users": "人数", "segment_monetary": "消费金额",
    "view_to_purchase_rate": "浏览购买率", "cart_to_purchase_rate": "加购购买率",
    "view_to_cart_rate": "浏览加购率", "paying_user_rate": "付费率", "arppu": "人均付费金额",
}
STAGES = {"view": "浏览", "cart_after_view": "浏览后加购", "purchase_after_cart": "加购后购买"}


def chart(rows, dimension, metric, title, kind="bar", flags=(), unit=""):
    if not 2 <= len(rows) <= 100:
        return None
    labels, values = [], []
    for row in rows:
        key, value = row.get(dimension), row.get(metric)
        if key is None or type(value) not in (int, float) or not math.isfinite(value):
            return None
        label = str(key)
        if not label or len(label) > 120 or label in labels:
            return None
        labels.append(STAGES.get(label, label) if dimension == "stage" else label)
        values.append(round(100 * value, 6) if unit == "%" else value)
    if kind == "donut" and (min(values) < 0 or max(values) == 0):
        return None
    return {"title": title, "kind": kind, "labels": labels, "values": values, "unit": unit,
            "flags": [s for s in labels if s in flags]}


def imported(item, share):
    plan = item["arguments"]
    rows = item["result"]["rows"]
    if not plan.get("group_by"):
        return None
    title = (plan.get("metric") or "") + LABELS[plan["aggregate"]]
    by = {"month": "月份", "year": "年份", "day": "日期"}.get(plan.get("bucket"), plan["group_by"])
    # A ranked subset must not be drawn as 100% of the population.
    kind = "line" if plan.get("bucket") and plan["order"] == "period" else "bar"
    if share and len(rows) < plan["limit"] and plan["aggregate"] in ("sum", "count"):
        kind = "donut"
    return chart(rows, "dimension", "result", f"{by} · {title}", kind)


def charts_for(turn):
    if turn.get("input_error") or turn.get("mode") == "clarification":
        return []
    analysis = turn.get("analysis") or {}
    if analysis and analysis.get("status") != "complete":
        return []
    items = turn.get("results", [])
    if any(i["result"].get("status") != "snapshot" or
           i["result"].get("coverage", {}).get("complete") is False for i in items):
        return []
    flags = {day for i in items if i["tool"] == "get_data_quality"
             for day in i["result"].get("flagged_dates", [])}
    question = turn.get("resolved_question") or turn.get("question", "")
    charts = []

    def add(spec):
        if spec and spec not in charts:
            charts.append(spec)

    if turn.get("mode") == "analysis":
        add(chart(turn.get("sensitivity", []), "scope", "growth", "日均 GMV 增幅 · 敏感性分析", unit="%"))
    for item in items:
        tool, data = item["tool"], item["result"]
        if tool == "query_source":
            add(imported(item, data.get("verified_share", False)))
        elif tool == "get_funnel" and data.get("unordered_status") == "snapshot":
            add(chart(data.get("strict_funnel", []), "stage", "users", "严格转化漏斗", "funnel", unit="人"))
        elif tool == "get_rfm":
            metrics = ("users", "segment_monetary") if "用户占比" in question else ("segment_monetary", "users")
            for metric in metrics:
                add(chart(data.get("segments", []), "user_segment", metric,
                          "RFM · " + METRICS[metric] + "构成", "donut"))
        elif tool in ("get_kpis", "get_data_quality"):
            rows = data.get("daily") or data.get("daily_snapshot", [])
            metrics = {"gmv": "gmv", "销售额": "gmv", "活跃": "dau", "dau": "dau", "订单": "orders",
                       "客单价": "aov", "aov": "aov", "arppu": "arppu", "购买人数": "purchase_users",
                       "付费用户率": "paying_user_rate", "付费率": "paying_user_rate", "购买用户": "purchase_users",
                       "浏览人数": "view_users", "加购人数": "cart_users", "事件": "events"}
            default = "gmv" if not question or tool == "get_data_quality" else None
            metric = next((v for k, v in metrics.items() if k in question.lower()), default)
            if not metric:
                continue
            if metric == "dau" and tool == "get_data_quality":
                metric = "active_users"
            add(chart(rows, "dt", metric, "每日 " + METRICS[metric], "line", flags,
                      "%" if metric.endswith("_rate") else ""))
        elif tool == "query_sql":
            rows = data.get("rows", [])
            if turn.get("mode") == "analysis" and rows and "purchase_events" in rows[0]:
                # The audited dates are already marked on the full series.
                continue
            if not rows:
                continue
            dim = next((k for k in ("dt", "month", "brand", "user_segment") if k in rows[0]), None)
            if dim:
                for metric in rows[0]:
                    if metric in METRICS:
                        title = {"dt": "日期", "month": "月份", "brand": "头部品牌", "user_segment": "分群"}[dim]
                        add(chart(rows, dim, metric, title + " · " + METRICS[metric], "bar", flags,
                                  "%" if metric.endswith("_rate") else ""))
    return charts[:6]
