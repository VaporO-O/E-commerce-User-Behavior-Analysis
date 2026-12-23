"""Explicit opt-in smoke test of the model planner, using only synthetic developer cases."""

import argparse
import json
import os
from pathlib import Path

from agent import config, app
from agent.observability import collect
from .dataset import load
from .execute import model_sql

SAMPLE = ("S002", "S005", "S008", "S011", "S013", "S014", "S018", "S021", "S023", "S026")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--paid", action="store_true", required=True)
    parser.add_argument("--limit", type=int, choices=range(1, 11), required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    config.load_provider()
    if not app.model_configured():
        raise ValueError("没有可用模型配置")
    cases, digest = load()
    by_id = {
        c["id"]: c
        for c in cases
        if c["suite"] == "sql" and c["split"] == "dev" and c["source"] == "orders" and c["origin"] == "codex"
    }
    args.out.parent.mkdir(exist_ok=True, parents=True)
    with args.out.open("x", encoding="utf8") as file:
        for name in SAMPLE[: args.limit]:
            with collect() as trace:
                try:
                    result = model_sql(by_id[name])
                except Exception as error:
                    result = {"mode": "error", "answer": "", "error": type(error).__name__}
                stats = trace.finish(result, 200)
            usage = {k: stats[k] for k in ("id", "tokens", "model_calls", "ms")}
            file.write(
                json.dumps(
                    {
                        "case": name,
                        "model": os.getenv("AGENT_MODEL"),
                        "dataset": digest,
                        "usage": usage,
                        "result": result,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            file.flush()
            print(name, result["mode"], usage["tokens"], flush=True)
            if any(s["failed"] for s in trace.spans if s["name"] == "model"):
                break


if __name__ == "__main__":
    main()
