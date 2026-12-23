"""Resolve short follow-ups using verified slots only. History is never a model prompt."""
from datetime import date, timedelta
from decimal import Decimal
import re

from agent import app, briefs, catalog, knowledge, queries


METRICS = {
    "GMV": r"gmv",
    "客单价": r"客单价?|aov",
    "ARPPU": r"arppu",
    "购买用户数": r"购买用户数?",
    "付费用户率": r"付费用户率",
    "复购率": r"复购率",
    "日活跃用户": r"日活(?:跃用户数?)?|dau",
    "订单数": r"订单数|多少单",
    "总活跃用户": r"总活跃用户",
    "平均购买频次": r"平均购买频次",
}
FIELDS = {spec["name"]: key for key, spec in catalog.METRICS.items()
          if spec["name"] in METRICS and key not in {"gmv", "arppu"}}
PATHS = {
    "浏览到购买": ("view", "purchase_after_cart", "view_to_purchase_rate"),
    "浏览到加购": ("view", "cart_after_view", "view_to_cart_rate"),
    "加购到购买": ("cart_after_view", "purchase_after_cart", "cart_to_purchase_rate"),
}
RELATIVE = re.compile(r"前一天|上一天|后一天|下一天|次日")
OTHER_TOPIC = re.compile(r"流失|分层|rfm|召回|品牌|漏斗|定义|口径|公式|拆解|分解|每月|按月|月度", re.I)
COMPARE = re.compile(r"对比|相比|比较|相差|比一比|比.{0,8}(多少|如何|呢)|比[？?]?$|增长了多少|涨了多少")
FOLLOW = re.compile(r"那|呢|刚才|改成|改为|换成|换到|再看|还有|同期|当天|当日|这天|这段|它|继续")
DATE_ONLY = re.compile(r"(?:那|再看|换成|改成|改为|换到|看下|看|查下|查|是)?[\d年月日号到至和与./~\-]+(?:呢|的呢)?[?？。]?")
RATE_ANALYSIS = re.compile(r"品牌|定义|公式|口径|为什么|超过|各阶段|混用|分母|异常|归因|补录|暴涨|活动|原因|分析")

# Only carry a previous metric across a short edit. An unknown business term must
# stay in the question sent to the planner, even when it contains a known date.
EDIT_WORDS = re.compile(
    r"一共|总共|共有|合计|只看|前\d+名|\d+月份|"
    r"把刚才的结果|刚才|上一个结果|再查|再看|看下|看看|请问|帮我|查询|改成|改为|换成|换到|"
    r"换为|继续|全期|全部日期|整个周期|前一天|上一天|后一天|下一天|次日|当天|当日|这天|同期|还有|这段|"
    r"对比|比较|相比|相差|比一比|比|增长|变化|涨|多少|如何|最高|最低|最大|最小|top|"
    r"[\d年月日号天前到至和与那的呢了是有为查问看再一下在吗呀吧啊、，。？！,.?~/-]", re.I)


def short_edit(text, metric):
    if metric in METRICS:
        text = re.sub(METRICS[metric], "", text, flags=re.I)
    return not EDIT_WORDS.sub("", text)


def label(query):
    if not query:
        return "全期"
    return query.get("date") or f"{query['start_date']} 至 {query['end_date']}"


def clarify(context, kind, message, choices, **slots):
    pending = {"kind": kind, "choices": choices, **slots}
    turn = {"answer": message, "choices": choices, "mode": "clarification",
            "tool_trace": [], "evidence": [], "results": [], "tokens": 0}
    return turn, context | {"pending": pending}


def verified(response):
    results = [item["result"] for item in response.get("results", [])
               if item["tool"] != "get_metric_definition"]
    return bool(results) and not response.get("input_error") and all(
        result.get("status") == "snapshot" and result.get("evidence")
        and result.get("coverage", {}).get("complete", True) for result in results)


def local_result(name, query, text):
    result = app.dispatch_tool(name, query)
    answer = text(result) if result["status"] == "snapshot" else app.summarize_result(name, result)
    return {"mode": "deterministic", "query": query, "answer": answer, "tool_trace": [name],
            "results": [{"tool": name, "arguments": query, "result": result}],
            "evidence": result["evidence"], "tokens": 0}


def metric_answer(metric, query):
    def render(row):
        value = row.get(FIELDS[metric])
        scope = "day" if "date" in query else "range" if query else "full"
        if value is None or scope not in catalog.METRICS[FIELDS[metric]]["scope"]:
            return f"{label(query)} 的{metric}不可用，不能跨日累加去重人数或会话数。"
        number = f"{value:.2%}" if metric.endswith("率") else f"{value:,}"
        note = "订单以去重的 user_session 近似。" if metric == "订单数" else ""
        if metric == "付费用户率":
            users = row.get("dau") if query else row.get("total_users")
            note = f"购买用户 {row['paying_users']:,} 人 ÷ 活跃用户 {users:,} 人。"
        return f"{label(query)} 的{metric}为 {number}。{note}"
    return local_result("get_kpis", query, render)


def conversion(path, query):
    start, end, field = PATHS[path]

    def render(result):
        if query:
            value = result.get(field)
            rate = f"{value:.2%}" if value is not None else "不可用"
            return f"{label(query)} {path}的同日无序人数比为 {rate}。{result['rate_interpretation']}"
        stages = {r["stage"]: r["users"] for r in result["strict_funnel"]}
        a, b = stages.get(start), stages.get(end)
        if not a or b is None:
            return "严格漏斗缺少可用分子或分母。"
        return (f"全期严格{path}转化率为 {b / a:.2%}（{b:,} ÷ {a:,}）。"
                "严格漏斗要求先浏览，再加购，最后购买。")
    return local_result("get_kpis" if query else "get_funnel", query, render)


def clarify_rate(previous, query, path=None):
    if "date" in query:
        options = [f"同日无序{k}" for k in PATHS if not path or path == k] + ["付费用户率"]
        message = f"{label(query)} 只有同日无序人数比和付费用户率。也可以切换到全期严格漏斗。"
        options.append("全期严格" + (path or "浏览到购买"))
    elif query:
        options = ["全期严格" + k for k in PATHS] + ["全期付费用户率"]
        message = "区间内无法跨日去重，暂不能计算该区间转化率。需要查看哪种全期口径？"
    else:
        options = ["严格" + k for k in PATHS] + ["付费用户率"]
        message = "你想看哪种转化率？严格漏斗按行为顺序统计，付费用户率以全部活跃用户为分母。"
    return clarify(previous, "rate", message, options, query=query)


def compare_gmv(current, base):
    question = f"对比 {current} 和 {base} 的 GMV，分别是多少？"
    response = app.deterministic_answer(question)
    if not verified(response):
        return question, response
    amounts = {row["dt"]: Decimal(str(row["gmv"])) for row in response["results"][0]["result"]["rows"]
               if row.get("gmv") is not None}
    if current not in amounts or base not in amounts:
        response.update(answer="缺少对照日期的 GMV，无法计算变化。", input_error="missing_data")
        return question, response
    diff = amounts[current] - amounts[base]
    growth = f"变化率 {diff / amounts[base]:+.2%}。" if amounts[base] else "基期为 0，无法计算增长率。"
    quality = app.dispatch_tool("get_data_quality", response["query"])
    response["results"].append({"tool": "get_data_quality", "arguments": response["query"], "result": quality})
    response["tool_trace"].append("get_data_quality")
    response["evidence"] = app.merge_evidence(response["results"])
    response["answer"] = (f"{current} GMV {amounts[current]:,.2f}，相较 {base} 的 {amounts[base]:,.2f}，"
                          f"变化额 {diff:+,.2f}，{growth}\n" + app.summarize_result("get_data_quality", quality))
    return question, response


def respond(question, context, answer, preview=False):
    normalized = catalog.normalize(question)
    if ("gmv" in normalized.lower() or context.get("metric") == "GMV") and re.search(
            "增长|环比|健康|诊断|分析|可持续|能持续|异常|变化了多少", normalized):
        from agent import growth
        try:
            pair = growth.periods(normalized, context)
            if pair:
                if preview:
                    return {}, context
                drivers = bool(re.search("原因|分析|诊断|健康|持续", normalized))
                report = growth.investigate(question, pair, drivers)
                if report.get("input_error"):
                    return report, context
                start, end = growth.bounds(pair[1])
                query = {"date": start} if start == end else {"start_date": start, "end_date": end}
                return report, {"metric": "GMV", "query": query, "comparison": pair}
        except ValueError:
            return clarify(context, "date", "请给出有效的基期和目标期，例如对比 10 月和 11 月的 GMV。", [], metric="GMV")
    response, state = resolve(normalized, context, briefs.preview if preview else answer)
    response = {"question": question, "resolved_question": normalized, **response}
    if preview:
        return {k: response[k] for k in ("answer", "evidence", "resolved_question") if k in response}, context
    if "knowledge" not in response:
        resolved = response["resolved_question"]
        sql_id = queries.example_id(resolved, response.get("query", {})) if "query_sql" in response["tool_trace"] else None
        response["knowledge"] = knowledge.retrieve(resolved, sql_id)
    return response, state


def overview(query):
    def render(row):
        active = row.get("dau" if query else "total_users")
        users = f"活跃用户 {app.format_number(active)}，" if active is not None else ""
        return (f"{label(query)}经营大盘\n{users}订单数 {app.format_number(row.get('orders'))}。"
                + app.summarize_result("get_kpis", row))
    return local_result("get_kpis", query, render)


def reference_answer(hit):
    """A cited definition or method, with no claim to a live business measurement."""
    return {"mode": "knowledge", "answer": hit["text"], "query": {}, "tool_trace": [],
            "results": [], "tokens": 0, "evidence": [app.source(hit["source"], hit["title"])],
            "knowledge": {"version": knowledge.index().version, "items": [hit]}}


def lookup(text, previous, query):
    """Only resolve concepts here. Measurements still go to verified business tools."""
    meanings = catalog.term_ids(text)
    metrics = catalog.metric_ids(text)
    concept = re.search(r"口径|定义|公式|含义|什么意思|是什么|什么是|如何计算|怎么算|怎么计算|分母|区别|有何不同", text)
    analysis = re.search(r"异常|归因|补录|暴涨|尖峰|为什么|拆解|分解|拆分|证明|效果|混用", text)
    if not query and re.search(r"护栏|SRM|样本比失衡|随机化|分桶|留存|打分|评分|漏斗顺序", text, re.I):
        hits = knowledge.index().search(text, 1, "document")
        if hits and not re.search("多少|人数|数值|实际值|查询|排名|归因|补录|暴涨|证明|效果", text):
            return reference_answer(hits[0]), previous
    if analysis:
        return None
    if concept and 1 <= len(metrics) <= 3 and not re.search("多少|排名|排行|对比|比较", text):
        results = [{"tool": "get_metric_definition", "arguments": {"metric": key},
                    "result": app.get_metric_definition(key)} for key in metrics]
        return ({"mode": "deterministic", "query": {}, "tokens": 0,
                 "answer": "\n".join(app.summarize_result(i["tool"], i["result"]) for i in results),
                 "tool_trace": [i["tool"] for i in results], "evidence": app.merge_evidence(results),
                 "results": results},
                previous)
    if meanings:
        key = meanings[0]
        spec = catalog.TERMS[key]
        if "options" in spec and not concept:
            return clarify(previous, "term", spec["text"] + " 请选择可查询的口径。", spec["options"])
        if concept or key == "churn_label":
            hit = next(d for d in knowledge.index().entries if d["kind"] == "term" and d["id"] == key)
            return reference_answer(hit), previous
    return None


def resolve(question, context, answer):
    previous = {k: v for k, v in context.items() if k != "pending"}
    pending = context.get("pending", {})
    old = previous.get("query", {})
    text = re.sub(r"\s+", "", question)
    choices = pending.get("choices", [])
    if text.rstrip("。？?") in choices:
        text = text.rstrip("。？?")
    elif re.fullmatch(r"第?[1-9]个?", text):
        index = int(re.search(r"\d", text)[0]) - 1
        if index < len(choices):
            text = choices[index]
    if pending.get("kind") == "term" and text in choices:
        question = text
        text = re.sub(r"\s+", "", question)
    found = [k for k, regex in METRICS.items() if re.search(regex, text, re.I)]
    metric = found[0] if len(found) == 1 else None
    prior = previous.get("metric")
    anchor = old.get("date")
    relative = RELATIVE.search(text)
    compare = COMPARE.search(text)
    if pending.get("kind") == "comparison" and (text in choices or DATE_ONLY.fullmatch(text)):
        anchor = pending["reference"]
        compare, metric = True, "GMV"
    short_day = re.search(r"(?<![\d月/.-])(\d{1,2})[日号]", text)
    count = re.search(r"(?:前|top)(\d+)", text, re.I)
    path = next((name for name in PATHS if re.search(name.replace("到", "(?:到|至|→|转|-)"), text)), None)
    rate_request = not RATE_ANALYSIS.search(text) and (
        "转化率" in text or path and ("严格" in text or "无序" in text or pending.get("kind") == "rate"))
    follow = FOLLOW.search(text) or DATE_ONLY.fullmatch(text) or relative or compare or count or short_day
    full = re.search("全期|全部日期|整个周期", text)
    try:
        query = app.extract_date_args(text)
        if short_day and not query:
            if not anchor:
                return clarify(previous, "date", "请补充月份和日期，例如 11 月 17 日。", [],
                               metric=metric or prior)
            query = {"date": date.fromisoformat(anchor).replace(day=int(short_day[1])).isoformat()}
    except ValueError:
        return clarify(previous, "date", "日期无效，请重新输入具体日期，例如 2019-11-17。", [],
                       metric=metric or prior)
    if re.search(r"退款|退货|利润|物流|广告费|投放成本", text):
        return app.deterministic_answer(question), previous
    if app.clarification(RELATIVE.sub("", text)):
        return clarify(previous, "date", app.clarification(text), [], metric=metric or prior)
    if relative:
        if compare and query.get("date"):
            anchor = query["date"]
        elif not anchor or query:
            return clarify(previous, "date", "需要一个明确的查询日。请直接给出要查的日期，例如 11 月 16 日。",
                           [], metric=metric or prior)
        offset = -1 if relative[0] in ("前一天", "上一天") else 1
        query = {"date": (date.fromisoformat(anchor) + timedelta(days=offset)).isoformat()}

    supplied_date = bool(query)
    if pending.get("kind") == "date" and query and DATE_ONLY.fullmatch(text):
        metric = pending.get("metric")
    if pending.get("kind") in {"metric", "rate"} and not query and not full and (
            text in choices or path or (metric and len(text) <= 8)):
        query = pending["query"]
        follow = True
    elif not query and not full and follow and not OTHER_TOPIC.search(text) and (metric or rate_request or count):
        query = old

    def done(resolved, result, **slots):
        state = slots if verified(result) else previous
        return result | {"resolved_question": resolved}, state

    reference = lookup(text, previous, query)
    if reference:
        result, state = reference
        return result | {"resolved_question": question}, state
    if ("overview" in catalog.term_ids(text) or (prior == "经营大盘" and short_edit(text, None))) and not re.search(
            "异常|暴涨|归因|补录|增长|原因|趋势|对比|比较|为什么", text):
        return done(f"{label(query)} 经营大盘", overview(query), metric="经营大盘", query=query)
    if text == "查看RFM重要价值用户":
        def render(row):
            segment = next((r for r in row["segments"] if r["user_segment"] == "重要价值用户"), None)
            if not segment:
                return "当前快照未提供重要价值用户分层。"
            return (f"全期 RFM 重要价值用户 {segment['users']:,} 人，"
                    f"消费金额 {segment['segment_monetary']:,.2f}，占比 {segment['monetary_ratio']:.2%}。")
        return done(question, local_result("get_rfm", {}, render), query={})

    if rate_request:
        if not path or (query and ("date" not in query or "无序" not in text)) or ("无序" in text and not query):
            return clarify_rate(previous, query, path)
        name = ("同日无序" if query else "严格") + path
        return done(f"{label(query)} {name}", conversion(path, query), metric=name, query=query)

    simple = not OTHER_TOPIC.search(text) and not re.search(
        "为什么|如何计算|怎么算|异常|归因|暴涨|增长原因|原因|活动|高于|低于|超过|预测|建议|分析|趋势|退款|利润|退货", text)
    edit = short_edit(text, metric)
    if not found and simple and follow and edit and (query or count or compare or full):
        metric = metric or prior
    if not metric and simple and (DATE_ONLY.fullmatch(text) or relative or (compare and not found)):
        return clarify(previous, "metric", f"想查询{label(query)}的哪个指标？",
                       ["GMV", "客单价", "购买用户数", "转化率"], query=query)
    if simple and compare and metric == "GMV" and not (anchor and supplied_date) and "start_date" not in query:
        reference = query.get("date") or anchor
        if not reference:
            return clarify(previous, "date", "请给出要比较的两个具体日期，例如对比 11 月 16 日和 17 日的 GMV。",
                           [], metric=metric)
        return clarify(previous, "comparison", f"要把 {reference} 的 GMV 和哪一天比较？",
                       ["和前一天比", "和后一天比"], reference=reference)
    if simple and compare and anchor and query.get("date") and metric == "GMV":
        current, base = anchor, query["date"]
        if pending.get("kind") != "comparison" and re.match(r"(?:那)?(?:\d+号|前一天|后一天|上一天|下一天)比", text):
            current, base = base, current
        resolved, result = compare_gmv(current, base)
        return done(resolved, result, metric="GMV", query={"date": current})
    if simple and metric == "GMV" and (count or re.search("最高|最低|最大|最小", text) or (
            previous.get("rank") and follow and not found and "date" not in query)) and not compare:
        rank = previous.get("rank", {}) if follow else {}
        n = min(queries.MAX_ROWS, max(1, int(count[1]))) if count else rank.get("n", 1)
        direction = rank.get("direction", "最高")
        if re.search("最高|最低|最大|最小", text):
            direction = "最低" if re.search("最低|最小", text) else "最高"
        resolved = f"{label(query)} GMV {direction}的前 {n} 天"
        return done(resolved, app.deterministic_answer(resolved), metric=metric, query=query,
                    rank={"n": n, "direction": direction})
    if simple and edit and metric in FIELDS and not compare and not count:
        result = metric_answer(metric, query)
        if result["results"][0]["result"].get(FIELDS[metric]) is None:
            result["input_error"] = "unavailable_metric"
        return done(f"{label(query)} {metric}", result, metric=metric, query=query)
    resolved = question
    if simple and edit and metric and not compare and (query or full):
        if metric in ("GMV", "客单价", "ARPPU"):
            resolved = f"{label(query)} {metric} 是多少？"
            return done(resolved, app.deterministic_answer(resolved), metric=metric, query=query)
        elif metric not in METRICS:
            if metric.startswith("同日无序") and "date" in query:
                return done(f"{label(query)} {metric}", conversion(metric[4:], query), metric=metric, query=query)
            return clarify_rate(previous, query)
    if re.fullmatch(r"(?:那|这天|当天|它)?(?:为什么|为什么会这样|原因呢|有什么异常|异常吗)[？?。]?", text) and anchor:
        resolved = f"{anchor} {prior or ''} 有异常吗？请核对数据质量并说明可能原因。"
        query, metric = old, prior
    result = answer(resolved)
    if OTHER_TOPIC.search(text):
        metric = None
    return done(resolved, result, metric=metric, query=result.get("query", query))
