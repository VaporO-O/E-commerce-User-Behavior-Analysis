"""Evidence-bound GMV comparisons with data-dependent anomaly investigation."""
import calendar
from datetime import date, timedelta
from decimal import Decimal
import re

from agent import app, knowledge, queries
from agent.planner import Incomplete, Repairable, Task, run


def periods(text, context):
    """Return (baseline, target) in ISO month or day precision. Never guess another year."""
    compact = re.sub(r"\s+", "", text).lower()
    if context.get("comparison") and re.fullmatch(
            r"(?:那|再)?(?:如果)?(?:剔除|排除|去掉|不算|扣除)异常(?:日期|日|窗口|天|数据)?(?:之后|后)?呢?[?？。]?", compact):
        return context["comparison"]
    if context.get("metric") == "GMV" and re.fullmatch(
            r"(?:那|这次|这样的)?(?:增长健康吗|增长是否健康|增长的?原因(?:呢|是什么)|环比呢|能持续吗)[?？。]?", compact):
        if context.get("comparison"):
            return context["comparison"]
        query = context.get("query", {})
        if query.get("date"):
            compact = query["date"] + "gmv增长诊断"
        elif query.get("start_date") and (query["start_date"], query["end_date"]) == bounds(query["start_date"][:7]):
            compact = query["start_date"][:7].replace("-", "年") + "月gmv增长诊断"
    if "gmv" not in compact or not re.search(r"分析|健康|诊断|可持续|增长的?原因|为什么增长|异常贡献|环比|增长了多少|变化了多少", compact):
        return None
    if re.search(r"同比|去年|品牌|商品|品类|利润|退款|每月|按月|预测|排名|最高|最低|前\d|上周|今天|昨日|昨天|最近", compact):
        return None
    # Leave ordinary day-to-day follow-ups to the conversation resolver.
    if re.search(r"前一天|上一天|前一日", compact) and not re.search("分析|健康|诊断", compact):
        return None
    if re.search(r"\d{1,2}月\d+(?!\d*月)|\d{4}-\d\d-\d\d|\d{1,2}/\d{1,2}", compact):
        if not re.search("分析|健康|诊断|增长的?原因|为什么增长|可持续", compact):
            return None
        query = app.extract_date_args(compact)
        if "date" not in query:
            return None
        target = date.fromisoformat(query["date"])
        if target == date.min:
            raise ValueError
        return [(target - timedelta(days=1)).isoformat(), target.isoformat()]
    matches = list(re.finditer(r"(?:(\d{4})年)?(\d{1,2})月", compact))
    if not matches:
        return None
    if len(matches) > 2:
        raise ValueError
    year = int(matches[0][1] or app.data_year()[0])
    dates = [date(int(m[1] or year), int(m[2]), 1) for m in matches]
    if len(dates) == 1:
        if dates[0].year == 1 and dates[0].month == 1:
            raise ValueError
        dates.insert(0, dates[0] - timedelta(days=1))
    elif re.search(r"月(?:的?gmv)?(?:相)?比", compact):
        dates.reverse()
    else:
        dates.sort()
    pair = [d.isoformat()[:7] for d in dates]
    if pair[0] == pair[1]:
        raise ValueError
    return pair


def bounds(key):
    if len(key) == 10:
        return key, key
    y, m = map(int, key.split("-"))
    return key + "-01", key + f"-{calendar.monthrange(y, m)[1]}"


def money(row):
    n = row.get("gmv")
    if type(n) not in (float, int) or not Decimal(str(n)).is_finite():
        raise Incomplete("金额字段缺失，不能将缺失值当作零。")
    return Decimal(str(n))


def change(a, b):
    if not a:
        return "不可用（基期为 0，无法计算增长率）"
    return f"{(b-a)/a:+.2%}"


def fetch(tool, params):
    result = app.dispatch_tool(tool, params)
    meta = result.get("snapshot", {})
    if (result.get("status") != "snapshot" or not result.get("evidence")
            or not meta.get("files") or not all(v.get("sha256") for v in meta["files"].values())
            or result.get("coverage", {}).get("complete") is False
            or result.get("query") != {k: v for k, v in params.items() if k != "sql"}):
        raise Incomplete("快照未通过版本、日期范围或完整性校验，请检查两期数据覆盖。")
    return {"tool": tool, "arguments": params, "result": result}


def rows_by_date(item, field):
    rows = item["result"][field]
    index = {r["dt"]: r for r in rows}
    if len(index) != len(rows):
        raise Incomplete("日数据存在重复日期，已停止汇总。")
    return index


def factors(rows):
    # Ratios of person-day counts, never distinct monthly user counts.
    if not rows or any(type(r.get(k)) is not int or r[k] < 0 for r in rows for k in ("dau", "purchase_users")):
        return None
    visits = sum(r["dau"] for r in rows)
    buyers = sum(r["purchase_users"] for r in rows)
    if not visits or not buyers or buyers > visits:
        return None
    return (Decimal(visits)/len(rows), Decimal(buyers)/visits, sum(map(money, rows))/buyers)


def investigate(question, pair, drivers=True):
    monthly = len(pair[0]) == 7
    start, end = min(bounds(k)[0] for k in pair), max(bounds(k)[1] for k in pair)
    scope = app.validate_dates(start_date=start, end_date=end)
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    if days > 366:
        raise ValueError
    sql = (queries.suggested_sql("按月汇总 GMV", scope) if monthly else
           queries.suggested_sql("对比两天 GMV", scope))

    def load_sql(_, correction=""):
        statement = sql.replace("FROM daily", "FROM quality") if correction else sql
        try:
            return fetch("query_sql", {**scope, "sql": statement})
        except ValueError:
            if correction:
                raise Incomplete("候选汇总路径都不可用，无法核对两期总额。") from None
            raise Repairable("日指标 SQL 被拒绝，改查质量表的同口径 GMV。") from None

    def totals(done):
        rows = rows_by_date(done["kpi"], "daily")
        if len(rows) != days or any((date.fromisoformat(start) + timedelta(days=i)).isoformat() not in rows
                                    for i in range(days)):
            raise Incomplete("日指标覆盖不完整。")
        grouped = [[r for day, r in rows.items() if day.startswith(k)] for k in pair]
        if not all(grouped):
            raise Incomplete("基期或目标期缺少日指标。")
        sums = [sum(map(money, group)) for group in grouped]
        reference = done["sql"]["result"]["rows"]
        values = {r.get("month"): r.get("total_gmv") for r in reference} if monthly else {
            r.get("dt"): r.get("gmv") for r in reference}
        if len(values) != len(reference) or any(
                k not in values or money({"gmv": values[k]}) != n for k, n in zip(pair, sums)):
            raise Incomplete("SQL 汇总和日指标不一致，不能发布增长率。")
        return grouped, sums

    def check_quality(done):
        item = fetch("get_data_quality", scope)
        quality = rows_by_date(item, "daily_snapshot")
        daily = rows_by_date(done["kpi"], "daily")
        if set(quality) != set(daily) or any(money(quality[d]) != money(daily[d]) for d in daily):
            raise Incomplete("质量记录与日指标的日期或金额不一致。")
        sources = [item, done["kpi"], done["sql"]]
        versions = {(s["result"]["snapshot"]["generated_at"], s["result"]["snapshot"]["metric_version"])
                    for s in sources}
        if len(versions) != 1 or not all(next(iter(versions))):
            raise Incomplete("数据版本不一致，无法联合分析。")
        return item

    def extra(quality, done):
        flagged = {d for d in quality["result"]["flagged_dates"] if any(d.startswith(k) for k in pair)}
        if not flagged:
            return []
        reason = f"发现 {len(flagged)} 个待复核日期"
        return [
            Task("flags", "核对异常日购买事件和金额", "query_sql", audit,
                 ("quality",), reason=reason),
            Task("sensitivity", "剔除标记日后重算日均变化", "calculate", sensitivity,
                 ("flags", "compare"), reason="检查异常日期对结论的影响"),
        ]

    def audit(done):
        flagged = {d for d in done["quality"]["result"]["flagged_dates"] if any(d.startswith(k) for k in pair)}
        if len(flagged) > queries.MAX_ROWS:
            raise Incomplete("待核对日期超过查询行数限制，请缩短时间窗口。")
        # All dates are verified against the contiguous ISO calendar in totals().
        dates = ", ".join("'" + date.fromisoformat(d).isoformat() + "'" for d in sorted(flagged))
        item = fetch("query_sql", {**scope, "sql":
            f"SELECT dt, purchase_events, gmv FROM quality WHERE dt IN ({dates}) ORDER BY dt"})
        rows = rows_by_date(item, "rows")
        quality = rows_by_date(done["quality"], "daily_snapshot")
        if (item["result"]["snapshot"] != done["quality"]["result"]["snapshot"]
                or set(rows) != flagged or any(money(rows[d]) != money(quality[d]) or
                type(rows[d].get("purchase_events")) is not int or
                rows[d]["purchase_events"] != quality[d].get("purchase_events") for d in rows)):
            raise Incomplete("异常日核对不一致，无法排除这些日期后重算。")
        return item

    def sensitivity(done):
        flagged = set(rows_by_date(done["flags"], "rows"))
        clean = [[r for r in group if r["dt"] not in flagged] for group in done["compare"][0]]
        return [sum(map(money, g))/len(g) if g else None for g in clean]

    def build():
        jobs = [
            Task("kpi", "检查两期日指标与日期覆盖", "get_kpis", lambda _: fetch("get_kpis", scope)),
            Task("sql", "独立汇总两期 GMV", "query_sql", load_sql, ("kpi",), repair=load_sql),
            Task("compare", "核对总额、增量和增长率", "calculate", totals, ("kpi", "sql")),
            Task("quality", "核查缺失、零成交和尖峰", "get_data_quality", check_quality, ("compare",), extra),
        ]
        if drivers:
            jobs.append(Task("drivers", "分解日均活跃、付费占比与消费变化", "calculate",
                             lambda done: [factors(rows) for rows in done["compare"][0]], ("compare",)))
        return jobs

    done, analysis = run(build)
    results = [v for v in done.values() if isinstance(v, dict) and "tool" in v]
    response = {"mode": "analysis", "analysis": analysis, "question": question, "query": scope,
                "resolved_question": f"GMV 对比 · 基期 {pair[0]} · 目标期 {pair[1]}",
                "tool_trace": [r["tool"] for r in results], "results": results, "tokens": 0,
                "evidence": app.merge_evidence(results), "knowledge": knowledge.retrieve("GMV 拆解 异常归因")}
    if analysis["error"]:
        return response | {"answer": f"无法完成 {pair[0]} 与 {pair[1]} 的比较。" + analysis["error"],
                           "input_error": "incomplete_analysis"}
    grouped, (a, b) = done["compare"]
    lines = [f"{pair[1]} GMV {b:,.2f}，基期 {pair[0]} 为 {a:,.2f}，变化额 {b-a:+,.2f}，变化率 {change(a,b)}。"]
    if monthly:
        means = [total/len(rows) for total, rows in zip((a,b), grouped)]
        lines.append(f"按日均比较，{means[0]:,.2f} → {means[1]:,.2f}，变化 {change(*means)}。")
    if done.get("drivers") and all(done["drivers"]):
        left, right = done["drivers"]
        lines.append(f"日均活跃 {left[0]:,.1f} → {right[0]:,.1f}（{change(left[0], right[0])}），"
                     f"购买人天占活跃人天的比例 {left[1]:.2%} → {right[1]:.2%}"
                     f"（{100*(right[1]-left[1]):+.2f} 个百分点），"
                     f"每购买人天 GMV {left[2]:,.2f} → {right[2]:,.2f}（{change(left[2], right[2])}）。"
                     "同一用户跨日按多个人天计。")
    elif drivers:
        lines.append("存在零分母或缺少可用的人数字段，无法完整分解。")
    if "flags" in done:
        flagged = done["flags"]["result"]["rows"]
        lines.append(("待复核日期" if len(flagged) <= 5 else "待复核日期（仅列前 5 天）") + "\n" + "\n".join(
            f"{r['dt']} · 购买事件 {r['purchase_events']:,} · GMV {r['gmv']:,.2f}" for r in flagged[:5]))
        x, y = done["sensitivity"]
        if x is not None and y is not None:
            if monthly and means[0] and x:
                response["sensitivity"] = [
                    {"scope": name, "growth": float(round((end-start)/start, 4))}
                    for name, (start, end) in (("全部日期", means), ("剔除标记日", (x, y)))
                ]
            lines.append(f"剔除两期内全部 {len(flagged)} 个标记日后，日均 GMV {x:,.2f} → {y:,.2f}，"
                         f"变化 {change(x,y)}。这是敏感性分析，不能视为修正后的真实增长率。")
            if monthly and x and means[0] and means[1] > means[0] and y/x < means[1]/means[0]:
                lines.insert(0, f"日均 GMV 增幅对异常日期敏感。剔除前为 {change(*means)}，剔除后为 {change(x,y)}。")
        else:
            lines.append("剔除标记日后至少一期没有剩余日期，无法重算。")
        lines.append("存在异常窗口，暂不能认定增长健康或由活动带动。请核对订单流水、入库日志和活动排期。")
    else:
        lines.append("两期均未触发质量标记。仅凭这些记录仍不能判断活动因果效果或增长能否持续。")
    return response | {"answer": "\n\n".join(lines)}
