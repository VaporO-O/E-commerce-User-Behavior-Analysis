"""Bounded model planning, tool execution, evidence validation and recovery."""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from time import monotonic
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from agent import app, briefs, knowledge, queries


class Investigation(TypedDict, total=False):
    question: str
    query: dict
    messages: list
    calls: list
    results: list
    steps: list
    rounds: int
    answer: str
    error: str
    exception: str
    response: dict
    tokens: int
    sql_only: bool
    rendered: bool


def plan(state):
    started = monotonic()
    rounds = state["rounds"]
    choice = "required" if not rounds else ("none" if rounds >= app.MAX_TOOL_ROUNDS else "auto")
    candidates = set(app.choose_tools(state["question"]))
    if state["sql_only"]:
        candidates = {"query_sql"}
        choice = "required"
    elif rounds and briefs.needs_breakdown(state["question"]) and rounds < app.MAX_TOOL_ROUNDS:
        needs = {"get_kpis", "get_metric_definition"}
        for item in state["results"]:
            if item["tool"] == "get_kpis" or item["result"].get("metric") == "gmv":
                needs.discard(item["tool"])
        if needs:
            candidates = needs
            choice = "required"
    elif rounds and app.has_relevant_evidence(state["question"], state["query"], state["results"]):
        choice = "none"
    tools = [schema for schema in app.tool_schemas()
             if not candidates or schema["function"]["name"] in candidates]
    if candidates and not state["sql_only"] and not rounds:
        for schema in tools:
            params = schema["function"]["parameters"]
            params["properties"]["presentation"] = {
                "type": "string", "enum": ["report", "analysis"],
                "description": "report 直接展示已核验的指标、口径、异常复核或因果边界。复杂推理用 analysis。"}
            params.setdefault("required", []).append("presentation")
    if state["sql_only"]:
        table = "brands" if "品牌" in state["question"] else "daily" if "gmv" in state["question"].lower() else None
        if table:
            fields = ", ".join(queries.TABLES[table][1].split())
            tools[0]["function"]["description"] = (
                f"生成一条 SQLite SELECT 查询，只可使用表 {table}({fields})。禁止 SELECT *。"
                "最多 50 行。不可累加逐日人数、订单和比率。")
    payload = {"model": os.getenv("AGENT_MODEL", "gpt-4o-mini"), "messages": state["messages"],
               "tools": tools, "tool_choice": choice, "temperature": 0, "max_tokens": 384}
    try:
        response = app.call_llm(os.environ["AGENT_LLM_URL"], os.getenv("AGENT_API_KEY", ""), payload)
        message = response["choices"][0]["message"]
        calls = message.get("tool_calls") or []
        tokens = int((response.get("usage") or {}).get("total_tokens", 0))
    except Exception as exc:
        return {"error": "llm_error", "exception": type(exc).__name__,
                "steps": state["steps"] + [{"node": "review" if rounds else "plan", "status": "error",
                                           "ms": round((monotonic()-started)*1000)}]}
    step = {"node": "plan" if not rounds else "review", "round": rounds + 1,
            "ms": round((monotonic() - started) * 1000), "tokens": tokens}
    update = {"steps": state["steps"] + [step], "tokens": state["tokens"] + tokens}
    if calls and rounds >= app.MAX_TOOL_ROUNDS:
        return update | {"error": "round_limit"}
    if not isinstance(calls, list) or len(calls) > 8:
        return update | {"error": "invalid_tool_call"}
    if not calls:
        return update | {"calls": [], "answer": message.get("content")}
    return update | {"calls": calls, "messages": state["messages"] + [message]}


def execute_tools(state):
    messages = list(state["messages"])
    steps = list(state["steps"])
    results = list(state["results"])
    ids = set()
    direct = not state["rounds"] and not state["sql_only"]
    for call in state["calls"]:
        if not isinstance(call, dict) or not isinstance(call.get("function"), dict):
            return {"error": "invalid_tool_call"}
        function, call_id = call["function"], call.get("id")
        name = function.get("name")
        if state["sql_only"] and name != "query_sql":
            return {"error": "invalid_tool_call"}
        if not isinstance(name, str) or name not in app.TOOLS or not isinstance(call_id, str) or not call_id or call_id in ids:
            return {"error": "invalid_tool_call"}
        ids.add(call_id)
        started = monotonic()
        try:
            raw = function.get("arguments", "{}")
            if not isinstance(raw, str):
                raise ValueError("参数必须是 JSON 字符串")
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and "presentation" in parsed:
                view = parsed.pop("presentation")
                if view not in ("report", "analysis") or name == "query_sql" or state["rounds"]:
                    raise ValueError("无效展示方式")
                direct = direct and view == "report"
            else:
                direct = False
            args = app.validate_tool_args(name, parsed)
            if name == "query_sql":
                if set(args) != {"sql"}:
                    raise ValueError("SQL 工具的日期由系统限定")
                args.update(state["query"])
            elif name != "get_metric_definition":
                if args and args != state["query"]:
                    raise ValueError("工具请求的日期与用户问题不一致")
                args = state["query"].copy()
            result = app.dispatch_tool(name, args)
            results.append({"tool": name, "arguments": args, "result": result})
        except (ValueError, TypeError) as exc:
            if name != "query_sql":
                return {"error": "invalid_tool_arguments"}
            result = {"status": "rejected", "warning": str(exc)[:160], "action": "请修正查询后重试"}
        step = {"node": "tool", "name": name, "status": result["status"],
                "ms": round((monotonic() - started) * 1000)}
        if name == "query_sql":
            step["detail"] = result.get("sql") or result.get("warning", "")
        steps.append(step)
        # The provider only needs aggregate business values, never the sample of user IDs.
        public = {key: value for key, value in result.items() if key not in {"snapshot", "sample", "evidence"}}
        if name != "query_sql" and result.get("evidence"):
            public["摘要"] = app.summarize_result(name, result)
        if name == "get_data_quality" and len(public.get("daily_snapshot", [])) > 7:
            public["daily_snapshot"] = [row for row in public["daily_snapshot"] if row["dt"] in result["flagged_dates"]][:7]
        messages.append({"role": "tool", "tool_call_id": call_id, "name": name,
                         "content": json.dumps(public, ensure_ascii=False)})
    update = {"steps": steps, "messages": messages, "results": results, "rounds": state["rounds"] + 1}
    if direct or (not state["sql_only"] and briefs.needs_breakdown(state["question"])):
        question, query = state["question"], state["query"]
        if briefs.report_ready(question, query, results) or briefs.outside_snapshot(query, results):
            update["answer"] = briefs.render(question, query, results)
            update["rendered"] = True
            steps.append({"node": "render", "status": "verified_tools"})
            return update
    if state["sql_only"]:
        if len(state["calls"]) != 1:
            return update | {"error": "invalid_tool_call"}
        # A model may select extra metrics. Project its own rows onto the requested
        # columns, preserving values, order and row count for the evidence check.
        reference_sql = queries.suggested_sql(state["question"], state["query"])
        if reference_sql and result["status"] == "snapshot":
            reference = app.query_sql(reference_sql, **state["query"])
            if reference["rows"]:
                fields = list(reference["rows"][0])
                if all(set(fields) <= row.keys() for row in result["rows"]):
                    result["display_columns"] = fields
                    result["rows"] = [{key: row[key] for key in fields} for row in result["rows"]]
        if result["status"] == "snapshot" and app.has_relevant_evidence(state["question"], state["query"], results[-1:]):
            update["results"] = results[-1:]
            update["answer"] = app.summarize_result("query_sql", results[-1]["result"])
        elif update["rounds"] >= app.MAX_TOOL_ROUNDS:
            update["error"] = "no_evidence"
        else:
            hint = result.get("warning") or "查询结果与需求不符，请检查排序、分组和返回字段。"
            messages.append({"role": "user", "content": f"{hint} 请修正 SQL，原样返回维度列和指标列。"})
    return update


def verify(state):
    results, answer, query = state["results"], state["answer"], state["query"]
    if not state["rounds"]:
        return {"error": "no_tool_calls"}
    rendered = state.get("rendered", False)
    if not rendered and briefs.needs_breakdown(state["question"]) and not state["sql_only"]:
        return {"error": "incomplete_breakdown"}
    if not app.has_relevant_evidence(state["question"], query, results) and not (
            rendered and briefs.outside_snapshot(query, results)):
        return {"error": "no_evidence"}
    if not isinstance(answer, str) or not answer.strip():
        return {"error": "empty_answer"}
    notices = []
    compact = re.sub(r"[\s*]", "", answer)
    for item in results:
        result = item["result"]
        if item["tool"] == "get_funnel" and re.search(r"(?<!不)(?:可以|允许|能够)(?:直接)?混用", compact):
            return {"error": "conflicting_evidence"}
        if item["tool"] == "get_data_quality":
            if (any(row.get("gmv") == 0 for row in result.get("daily_snapshot", []))
                    and re.search(r"无零成交|零成交[：:]?(无|没有|不存在)", compact)):
                return {"error": "conflicting_evidence"}
            if (query.get("date") and result.get("daily_snapshot")
                    and re.search("未包含在全期|不在.{0,5}(数据|全期)范围", compact)):
                return {"error": "conflicting_evidence"}
            for claim in re.finditer(r"(?:已证实|确认是|确定是)(?:订单)?(?:补录|活动增长)", compact):
                if not re.search(r"(?:未|没有|不能|无法|不足以|尚不可)(?:直接)?$", compact[:claim.start()]):
                    return {"error": "unsupported_attribution"}
        if result["status"] == "legacy_snapshot":
            notices.append("数据边界：本次含历史快照。")
        if result["status"] == "unavailable" and not rendered:
            notices.append("部分数据不可用。" + result.get("warning", ""))
        if result.get("assessment") == "incomplete":
            notices.append(result["conclusion"])
    # Render exact query rows locally, including all ranking results.
    sql_results = [item["result"] for item in results if item["tool"] == "query_sql" and item["result"]["status"] == "snapshot"]
    if sql_results and all(item["tool"] == "query_sql" for item in results):
        answer = app.summarize_result("query_sql", sql_results[-1])
    elif not rendered and not app.valid_claims(answer, results):
        return {"error": "unverified_numbers"}
    response = {"answer": "\n\n".join([*dict.fromkeys(notices), answer.strip()]), "mode": "llm", "query": query,
                "answer_source": "tool_report" if rendered else "sql_rows" if state["sql_only"] else "model_text",
                "tool_trace": [item["tool"] for item in results], "evidence": app.merge_evidence(results), "results": results}
    return {"response": response, "steps": state["steps"] + [{"node": "verify", "status": "pass"}]}


def fallback(state):
    response = app.llm_fallback(state["question"], state["error"], state.get("exception"))
    return {"response": response, "steps": state["steps"] + [{"node": "fallback", "reason": state["error"]}]}


@lru_cache(maxsize=1)
def graph():
    builder = StateGraph(Investigation)
    builder.add_node("plan", plan)
    builder.add_node("tools", execute_tools)
    builder.add_node("verify", verify)
    builder.add_node("fallback", fallback)
    builder.add_edge(START, "plan")
    builder.add_conditional_edges("plan", lambda s: "fallback" if s.get("error") else ("tools" if s["calls"] else "verify"))
    builder.add_conditional_edges("tools", lambda s: "fallback" if s.get("error") else ("verify" if s.get("answer") else "plan"))
    builder.add_conditional_edges("verify", lambda s: "fallback" if s.get("error") else END)
    builder.add_edge("fallback", END)
    return builder.compile()


def investigate(question, query):
    prompt = ("你是电商经营诊断助手。先调用工具，再基于工具结果用中文回答。对所有指定指标逐项给出原始数字和口径，"
              "金额保留两位小数，禁止虚构。日期用 YYYY-MM-DD。异常归因须先核查 get_data_quality，"
              "并将活动或补录标为待验证假设。查询失败可调整工具或 SQL。不要透露用户明细。"
              "回答时优先保留工具摘要的指标名称、数值和限制。日期已由系统绑定，不要传入日期参数。"
              "全期为 2019-10-01 至 2019-11-30。")
    if app.choose_tools(question):
        prompt += ("第一轮一次调用所有必要工具。常规数据查询、口径解释、分层、异常核查和召回因果边界"
                   "使用 presentation=report，由本地直接生成可信报告。仅对需要开放推理的问题选择 analysis。"
                   "GMV 拆解同时查询 get_kpis 和 gmv 定义。涉及 GMV 异常须同时查询 get_kpis 和 get_data_quality。"
                   "不要为单日异常调用全期漏斗。定义题指定对应 metric。")
    sql_only = bool(queries.suggested_sql(question, query)) or (
        queries.is_exploratory(question) and not set(app.choose_tools(question)) & {"get_data_quality", "get_metric_definition", "get_churn_priority", "get_rfm"})
    if sql_only:
        prompt = "调用 query_sql。sql 参数是一条 SQLite SELECT。只返回所需字段，保留原始列名。日期范围已经预筛。"
        if "品牌" in question:
            prompt += "品牌排名使用 brands，购买人数为 purchase_users，返回 brand 和排名指标，降序并限制行数。"
        elif re.search("按月|每月|月度", question):
            prompt += "按月汇总用 substr(dt,1,7) AS month, round(sum(gmv),2) AS total_gmv，按 month 分组并排序。"
        elif "start_date" in query and re.search("比较|对比|分别", question):
            prompt += "比较两天使用 daily 表，必须同时选择 dt 和指标列，WHERE dt IN (起始日期,结束日期)，按 dt 升序。"
        elif "gmv" in question.lower():
            prompt += "按日排名使用 daily 表，返回 dt, gmv，ORDER BY gmv 排序，LIMIT 指定天数。"
    retrieved = knowledge.retrieve(question, queries.example_id(question, query))
    prompt += knowledge.prompt_context(retrieved)
    scope = f"\n日期范围 {json.dumps(query)}" if query else ""
    messages = [{"role": "system", "content": prompt}, {"role": "user", "content": question + scope}]
    state = graph().invoke({"question": question, "query": query, "messages": messages,
                            "steps": [], "results": [], "rounds": 0, "tokens": 0, "sql_only": sql_only},
                           {"recursion_limit": 12})
    return state["response"] | {"workflow": state["steps"], "tokens": state["tokens"], "knowledge": retrieved}
