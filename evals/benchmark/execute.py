"""End-to-end adapters over isolated synthetic snapshots. No application database."""

from contextlib import closing
from functools import lru_cache
import sqlite3

from agent import app, dialogue, dynamic, knowledge, sources
from .truth import FIXTURES, TEAMS


@lru_cache(maxsize=3)
def snapshot(name):
    with closing(sqlite3.connect(":memory:")) as conn:
        builder = sources.Snapshot(conn)
        links = []
        if name == "staff":
            builder.add("teams", ["编号", "department", "city"], TEAMS, keys=["编号"])
            links.append({"column": "团队编号", "target": "teams", "field": "编号"})
        builder.add(name, *FIXTURES[name], relations=links)
        tables, data = builder.finish()
    return {
        "id": "synthetic-" + name,
        "kind": "fixture",
        "name": name,
        "version": "fixture-v1",
        "created": "synthetic",
        "tables": tables,
        "data": data,
    }


def respond(case, question, state, variant):
    source = case["source"]
    if source == "catalog":
        hits = knowledge.index().search(question, 3, strategy=variant)
        return {"ids": [h["id"] for h in hits], "mode": "retrieval"}, {}
    if source == "commerce":
        if variant == "single":
            return app.deterministic_answer(question), {}
        return dialogue.respond(question, state, app.deterministic_answer)
    fixture = snapshot(source)
    if variant == "single":
        from agent.source_analysis import intent

        question = intent(question).get("base", question)
    return dynamic.respond(question, fixture, state)


def model_sql(case):
    fixture = snapshot(case["source"])
    plans = dynamic.model_plans(case["turns"][0]["question"], fixture["tables"])
    if len(plans) != 1:
        return {"mode": "clarification", "answer": ""}
    plan = plans[0]
    sql, params, rows = dynamic.execute(fixture, plan)
    return {
        "mode": "source_model",
        "answer": "\n".join(dynamic.render_rows(plan, rows)),
        "tool_trace": ["query_source"],
        "results": [
            {
                "tool": "query_source",
                "arguments": plan.model_dump(),
                "result": {"sql": sql, "parameters": params, "rows": rows, "status": "snapshot"},
            }
        ],
    }
