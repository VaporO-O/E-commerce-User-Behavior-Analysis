"""Grounded summaries of tools selected by the model. Never issue extra queries here."""
from __future__ import annotations

import re
from agent import app


def needs_breakdown(question):
    return bool(re.search(r"gmv|成交额", question, re.I) and re.search(r"拆解|分解|拆分", question))


def report_ready(question, query, results):
    """Only serve complete, current, in-scope tool results via the short path."""
    names = {item["tool"] for item in results}
    candidates = set(app.choose_tools(question))
    if not names or not names <= candidates:
        return False
    for item in results:
        result = item["result"]
        if result.get("status") not in {"snapshot", "definition"} or not result.get("evidence"):
            return False
        if item["tool"] != "get_metric_definition" and result.get("query", {}) != query:
            return False
        if result.get("coverage", {}).get("complete") is False:
            return False
    if not app.has_relevant_evidence(question, query, results):
        return False
    text = re.sub(r"\s", "", question.lower())
    if re.search("预测|预算|增长策略|优化方案|策略建议|模拟|假如|敏感性", text):
        return False
    if "get_data_quality" in candidates and "get_data_quality" not in names:
        return False
    if needs_breakdown(question):
        if "get_kpis" not in names or not any(
                item["result"].get("metric") == "gmv" for item in results):
            return False
    if re.search("定义|如何计算|公式|怎么算|口径", text):
        expected = app.metric_from_question(question).get("metric")
        if expected and not any(item["result"].get("metric") in {expected, "catalog"} for item in results):
            return False
    if "get_data_quality" in names and re.search("gmv|成交额|客单价", text) and "get_kpis" not in names:
        return False
    return True


def outside_snapshot(query, results):
    """A verified out-of-window request supports only a local unavailability notice."""
    if not query or len(results) != 1 or results[0]["tool"] != "get_kpis":
        return False
    result = results[0]["result"]
    window = app.read_manifest().get("date_range") or {}
    return bool(result.get("status") == "unavailable" and not result.get("daily")
                and result.get("query") == query and result.get("snapshot", {}).get("status") == "snapshot"
                and window.get("start") and window.get("end")
                and ((query.get("date") or query["start_date"]) > window["end"]
                     or (query.get("date") or query["end_date"]) < window["start"]))


def quality_notes(result, question):
    rows = result["daily_snapshot"]
    focus = [r for r in rows if r["dt"] in result["flagged_dates"]] if len(rows) > 7 else rows
    notes = ["活动增长和补录都缺少直接证据，不能据此归因。", result["conclusion"]]
    for row in focus[:7]:
        notes.append(f"{row['dt']} 购买事件 {app.format_number(row.get('purchase_events'))} 次，"
                     f"购买用户 {app.format_number(row.get('purchase_users'))} 人，"
                     f"GMV {app.format_number(row.get('gmv'))}。")
        if "转化" in question and row.get("active_users") and row.get("purchase_users") is not None:
            rate = row["purchase_users"] / row["active_users"]
            notes.append(f"当日购买用户占活跃用户的 {rate:.2%}。严格有序漏斗只有全期结果，无法直接推断当日路径转化。")
    if len(focus) > 7:
        notes.append("这里只列出前七个标记日期，完整结果见工具数据。")
    notes.append("先将订单流水与当日购买事件逐笔比对，再检查入库时间、采集日志和活动排期。")
    return "\n".join(notes)


def render(question, query, results):
    window = app.read_manifest().get("date_range") or {}
    lines = []
    if query:
        scope = query.get("date") or f"{query['start_date']} 至 {query['end_date']}"
        lines.append(f"查询范围为 {scope}。")
    elif window.get("start") and window.get("end") and any(
            item["tool"] in {"get_kpis", "get_data_quality", "get_funnel", "get_rfm"} for item in results):
        lines.append(f"数据范围为 {window['start']} 至 {window['end']}。")

    for item in results:
        name, result = item["tool"], item["result"]
        if result.get("status") == "unavailable":
            lines.append(f"该日期的指标不可用。当前快照覆盖 {window['start']} 至 {window['end']}，不能用全期值代替。")
            continue
        if name == "get_data_quality":
            lines.append(quality_notes(result, question))
            continue
        if name == "get_funnel":
            numbers = set(re.findall(r"(?<!\d)\d{4,}(?!\d)", question.replace(",", "").replace("，", "")))
            buyers = {str(r["users"]) for r in result["strict_funnel"] + result["unordered_overview"]
                      if r["stage"] in {"purchase", "purchase_after_cart"}}
            if len(numbers) >= 2 and numbers - buyers:
                lines.append("提问中的购买人数与当前快照不完全一致，需核对旧报表的时间范围和路径条件。")
            lines.append("严格漏斗要求先浏览、再加购、最后购买。无序购买只要求发生过购买，同日比率的分子也未必属于分母。")
        if name == "get_rfm":
            lines.append("按消费额从高到低排列，金额占比按各层消费额占全体消费额计算。")
        lines.append(app.summarize_result(name, result))
        if name == "get_kpis":
            if re.search("频次|拆解|分解|拆分", question) and result.get("avg_frequency") is not None:
                lines.append(f"平均购买频次为 {app.format_number(result['orders'])} 个去重购买会话 ÷ "
                             f"{app.format_number(result['paying_users'])} 位购买用户 = {result['avg_frequency']:.4f} 次。"
                             "订单以去重的 user_session 近似。同一会话可有多条购买事件，省略频次会漏掉重复购买的贡献。")
            if re.search("付费率|付费用户率|复购率", question):
                for label, key in (("付费用户率", "paying_user_rate"), ("复购率", "repurchase_rate")):
                    if label in question or (key == "paying_user_rate" and "付费率" in question):
                        value = result.get(key)
                        lines.append(f"{label} {value:.2%}。" if value is not None else f"该范围的{label}不可用。")
        if name == "get_churn_priority" and re.search("效果|干预|证明|增量|收入", question):
            lines.append("要估计增量收入，可随机分配召回组和对照组，在相同窗口比较人均收入和触达成本。")
    return "\n\n".join(dict.fromkeys(lines))


def preview(question):
    """Local only. Never send an extra request to the model for a slow response."""
    data = app.deterministic_answer(question)
    if not data["results"]:
        return {}
    if data["tool_trace"] == ["query_sql"]:
        if data["results"][0]["result"]["status"] != "snapshot":
            return {}
    elif report_ready(question, data["query"], data["results"]):
        data["answer"] = render(question, data["query"], data["results"])
    else:
        return {}
    return {key: data[key] for key in ("answer", "tool_trace", "evidence")}
