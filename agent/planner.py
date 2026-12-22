"""A bounded LangGraph runner for dependent, locally verified analytical tasks."""
from dataclasses import dataclass
from functools import lru_cache
from time import monotonic
from typing import Callable, TypedDict

from langgraph.graph import END, START, StateGraph

MAX_TASKS = 10


class Incomplete(Exception):
    """Public, sanitized explanation of a blocked analysis."""


class Repairable(Incomplete):
    """Only explicitly recoverable failures may enter the repair branch."""


@dataclass(frozen=True)
class Task:
    key: str
    title: str
    tool: str
    execute: Callable
    depends: tuple[str, ...] = ()
    review: Callable | None = None
    repair: Callable | None = None
    reason: str = ""


class State(TypedDict, total=False):
    build: Callable
    jobs: list[Task]
    done: dict
    current: Task
    result: object
    error: str
    retry: bool
    repairs: int
    steps: list[dict]


def plan(state):
    jobs = state["build"]()
    return {"jobs": jobs, "steps": [], "done": {}, "repairs": 0, "error": ""}


def schedule(state):
    jobs = state["jobs"]
    if len(jobs) > MAX_TASKS or len({j.key for j in jobs}) != len(jobs):
        return {"error": "分析任务重复或超过步数上限。"}
    pending = [j for j in jobs if j.key not in state["done"]]
    if not pending:
        return {"current": None}
    for job in pending:
        if all(k in state["done"] for k in job.depends):
            return {"current": job, "retry": False}
    return {"error": "分析缺少前置任务，无法继续。"}


def execute(state):
    job = state["current"]
    step = {"id": job.key, "title": job.title, "tool": job.tool, "depends": list(job.depends),
            "reason": job.reason, "status": "ok", "attempt": 2 if state["retry"] else 1}
    start = monotonic()
    try:
        result = (job.repair(state["done"], state["steps"][-1]["detail"]) if state["retry"]
                  else job.execute(state["done"]))
        update = {"result": result}
    except Incomplete as exc:
        retry = isinstance(exc, Repairable) and job.repair and not state["repairs"]
        step.update(status="retry" if retry else "blocked", detail=str(exc))
        update = {"result": None, "error": "" if retry else str(exc)}
    step["ms"] = round((monotonic()-start)*1000)
    return update | {"steps": state["steps"] + [step]}


def review(state):
    job = state["current"]
    result = state["result"]
    try:
        additions = job.review(result, state["done"]) if job.review else []
    except Incomplete as exc:
        last = state["steps"][-1] | {"status": "blocked", "detail": str(exc)}
        return {"steps": state["steps"][:-1] + [last], "error": str(exc)}
    return {"jobs": state["jobs"] + (additions or []), "done": state["done"] | {job.key: result}}


@lru_cache(maxsize=1)
def graph():
    flow = StateGraph(State)
    for node in (plan, schedule, execute, review):
        flow.add_node(node.__name__, node)
    flow.add_node("repair", lambda s: {"retry": True, "repairs": s["repairs"] + 1})
    flow.add_edge(START, "plan")
    flow.add_edge("plan", "schedule")
    flow.add_conditional_edges("schedule", lambda s: END if s["error"] or not s["current"] else "execute")
    flow.add_conditional_edges("execute", lambda s: END if s["error"] else (
        "repair" if s["steps"][-1]["status"] == "retry" else "review"))
    flow.add_edge("repair", "execute")
    flow.add_conditional_edges("review", lambda s: END if s["error"] else "schedule")
    return flow.compile()


def run(build):
    state = graph().invoke({"build": build}, {"recursion_limit": 4*MAX_TASKS + 8})
    steps = state["steps"]
    seen = {s["id"] for s in steps}
    for job in state["jobs"]:
        if job.key not in seen:
            steps.append({"id": job.key, "title": job.title, "tool": job.tool, "status": "skipped",
                          "reason": job.reason, "depends": list(job.depends)})
    trace = {"status": "blocked" if state["error"] else "complete",
             "steps": steps, "repairs": state["repairs"], "error": state["error"]}
    return state["done"], trace
