"""Multi-step analyses of the selected snapshot. Model output never becomes SQL text."""
from datetime import date
from decimal import Decimal
import re

from agent import dynamic
from agent.planner import Incomplete, Repairable, Task, run
from agent.sources import SourceError


def intent(question):
    """Extract only supported *trailing* operations. Leave every filter in the base request."""
    text = question.strip().rstrip("。？?").removesuffix("呢")
    operations = []
    while len(operations) < 3:
        match = re.search(
            r"(?:[，,、；;]\s*|并且|并|以及|同时|和|再|，再)?(?:同时|并|再)?(?:计算|分析|统计|显示|给出|查看|求)?"
            r"(?:各组|各自|每组|各地区|各类别|每月|月度|的)?(占比|份额|环比增长率|环比变化|环比|记录数|平均值)$", text)
        if not match:
            break
        op = match[1]
        prefix = text[:match.start()].strip().rstrip("，,、")
        if op in ("平均值", "记录数") and not re.search(r"汇总|合计|求和|总额|总和|总计|占比|份额|环比", prefix):
            break
        key = "share" if op in ("占比", "份额") else "change" if "环比" in op else "avg" if op == "平均值" else "count"
        if key not in operations:
            operations.insert(0, key)
        text = prefix
    return {"base": text, "operations": operations} if operations else {}


def _local(tables, last, request):
    if not request:
        return None
    text = request["base"]
    if text in ("", "那", "再看", "那再看", "看看", "再算", "再算一下") and last:
        return dynamic.Plan(**last)
    if "change" in request["operations"] and "按月" not in text and "每月" not in text:
        if not re.search("按|每|季度|同比|周|日|年", text):
            text = "按月汇总" + text
    return dynamic.local_plan(text, tables, last)


def validate(plans, tables, operations):
    if not plans:
        raise Incomplete("无法确定统计口径，请提供明确的表名、分组字段和数值列。")
    if len({p.model_dump_json() for p in plans}) != len(plans):
        raise SourceError("计划包含重复查询。")
    if operations:
        if len(plans) != 1:
            raise SourceError("派生计算只需要一个基础汇总计划。")
        p = plans[0]
        if p.aggregate not in ("sum", "count") or not p.group_by:
            raise SourceError("占比和环比需要按字段分组的求和或记录数。")
        if "change" in operations and (p.bucket != "month" or p.limit != 50):
            raise SourceError("月环比需要完整的按月汇总，不能对排名结果计算。")
        if "avg" in operations and p.aggregate != "sum":
            raise SourceError("计算平均值需要指定可求和的数值列。")
    for p in plans:
        dynamic.compile_plan(p, tables)


def query(source, plan):
    try:
        sql, params, rows = dynamic.execute(source, plan)
    except SourceError as exc:
        raise Incomplete(str(exc)) from None
    return {"tool": "query_source", "arguments": plan.model_dump(),
            "result": {"sql": sql, "parameters": params, "rows": rows, "status": "snapshot"}}


def calculate(rows, total, operations, plan):
    if total is None or not rows:
        raise Incomplete("没有符合条件的数据，未计算派生指标。")
    if any(row["result"] is None for row in rows):
        raise Incomplete("部分分组没有有效数值，无法完整比较。")
    values = [Decimal(str(r["result"])) for r in rows]
    denominator = Decimal(str(total))
    complete = len(rows) < plan.limit
    if "change" in operations and not complete:
        raise Incomplete("月度结果达到行数上限，请缩短范围后复核。")
    if complete and abs(sum(values) - denominator) > max(Decimal(".000001"), abs(denominator)*Decimal("1e-12")):
        raise Incomplete("分组汇总与相同筛选条件下的总额不一致，已停止计算。")
    lines = dynamic.render_rows(plan, rows)
    if "share" in operations:
        if denominator <= 0 or any(n < 0 for n in values):
            raise Incomplete("合计非正或分组含负值，不宜解释为构成占比。")
        for i, value in enumerate(values):
            lines[i] += f" · 占比 {value/denominator:.2%}"
    if "change" in operations:
        previous = None
        for i, value in enumerate(values):
            try:
                month = date.fromisoformat(str(rows[i]["dimension"]) + "-01")
            except ValueError:
                raise Incomplete("分组结果含无效或缺失月份。") from None
            ordinal = month.year * 12 + month.month
            if previous is None:
                note = "首月无基期"
            elif ordinal != previous + 1:
                note = "缺少上月数据"
            elif values[i-1] <= 0:
                note = "基期非正，无法计算"
            else:
                note = f"{(value-values[i-1])/values[i-1]:+.2%}"
            lines[i] += " · 环比 " + note
            previous = ordinal
    return [f"相同筛选条件下的总计 {dynamic.display(total)}。"] + lines


def respond(base, source, tables, state, last, request, use_model):
    question = base["question"]
    operations = request.get("operations", [])
    scoped = {**source, "tables": tables}
    local = _local(tables, last, request)
    model = not local and use_model
    if not local and not model:
        raise SourceError("请给出可识别的分组和数值列，例如「按地区汇总金额并计算占比」。")

    def propose(_, correction=""):
        try:
            plans = [local] if local else dynamic.model_plans(question, tables, correction)
        except dynamic.InvalidPlan as exc:
            raise Repairable(str(exc)) from None
        except SourceError as exc:
            raise Incomplete(str(exc)) from None
        try:
            validate(plans, tables, operations)
            if model:
                _, required = dynamic.split_filter(question, tables)
                if any(f not in p.filters for f in required for p in plans):
                    raise SourceError("所有计划必须保留问题中的明确筛选条件。")
        except SourceError as exc:
            raise Repairable(str(exc)) from None
        return plans

    def expand(plans, _):
        jobs = []
        for i, plan in enumerate(plans):
            label = (plan.metric or "") + dynamic.LABELS[plan.aggregate]
            if "change" in operations:
                plan = plan.model_copy(update={"order": "period"})
            jobs.append(Task(f"query{i}", f"{plan.table} · {label}", "query_source",
                             lambda _, p=plan: query(scoped, p), ("plan",)))
        primary = plans[0]
        if "share" in operations or "change" in operations:
            total = primary.model_copy(update={"group_by": None, "group_table": None, "bucket": None,
                                               "order": "desc", "limit": 1})
            jobs.append(Task("total", "保留筛选条件，独立复算总计", "query_source",
                             lambda _: query(scoped, total), ("plan",)))
            jobs.append(Task("derive", "校验分母与分组，计算" + "、".join(
                name for op, name in [("share","占比"), ("change","环比")] if op in operations),
                "calculate", lambda d: calculate(d["query0"]["result"]["rows"],
                d["total"]["result"]["rows"][0]["result"], operations, primary), ("query0", "total")))
        for op in ("count", "avg"):
            if op in operations:
                extra = primary.model_copy(update={"aggregate": op, "metric": primary.metric if op == "avg" else None})
                jobs.append(Task(op, "按同一口径查询" + dynamic.LABELS[op], "query_source",
                                 lambda _, p=extra: query(scoped, p), ("plan",)))
        return jobs

    done, trace = run(lambda: [Task("plan", "拆分目标并校验表、字段和筛选条件",
                                    "model_plan" if model else "local_plan", propose, review=expand,
                                    repair=propose if model else None)])
    response = base | {"analysis": trace}
    if trace["error"]:
        return response | {"mode": "clarification", "answer": "分析暂停。" + trace["error"]}, (
            state | {"plan": last} if last else state)
    results = [v for v in done.values() if isinstance(v, dict) and v.get("tool") == "query_source"]
    parts = []
    for key, value in done.items():
        if key in ("plan", "total", "derive"):
            continue
        plan = dynamic.Plan(**value["arguments"])
        if key == "query0" and "share" in operations:
            value["result"]["verified_share"] = True
        lines = done["derive"] if key == "query0" and "derive" in done else dynamic.render_rows(
            plan, value["result"]["rows"])
        title = f"{plan.table} · {plan.group_by or '全表'}\n" if len(results) > 1 else ""
        parts.append(title + ("\n".join(lines) or "没有符合条件的记录。"))
    bindings = [r["result"]["parameters"] for r in results]
    updated = state | {"plan": done["query0"]["arguments"]} if len(done["plan"]) == 1 else state
    return response | {"mode": "source_model" if model else "source_local", "answer": "\n\n".join(parts),
                       "results": results, "parameters": bindings if any(bindings) else [],
                       "tool_trace": [r["tool"] for r in results]}, updated
