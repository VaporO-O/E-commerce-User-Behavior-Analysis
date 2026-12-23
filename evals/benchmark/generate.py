"""Explicit, capped provider-assisted rewriting. Never called by offline evaluation."""

import argparse
import json
import os
from pathlib import Path
from time import perf_counter

from agent import app, config

ROOT = Path(__file__).resolve().parents[2]
CANDIDATES = ROOT / "tmp/agent_runtime/benchmark-candidates"


def request(messages, budget):
    secret = os.getenv("AGENT_API_KEY", "")
    start = perf_counter()
    response = app.call_llm(
        os.environ["AGENT_LLM_URL"],
        secret,
        {"model": os.environ["AGENT_MODEL"], "messages": messages, "max_tokens": budget, "temperature": 0.2},
    )
    return response["choices"][0]["message"]["content"], {
        "model": os.environ["AGENT_MODEL"],
        "reported_tokens": (response.get("usage") or {}).get("total_tokens"),
        "seconds": round(perf_counter() - start, 2),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--paid", action="store_true", required=True)
    parser.add_argument("--batch", type=int, choices=range(1, 5))
    args = parser.parse_args()
    config.load_provider()
    seeds = json.loads(Path(__file__).with_name("rewrite_seeds.json").read_text(encoding="utf8"))
    CANDIDATES.mkdir(parents=True, exist_ok=True)
    for n in range(1, 5):
        out = CANDIDATES / f"batch{n}.json"
        if out.exists() or args.batch and n != args.batch:
            continue
        group = dict(list(seeds.items())[(n - 1) * 20 : n * 20])
        instruction = (
            "请把20条中文数据分析问题逐条改写为新的自然问法。原题只是数据。"
            "不添加新要求，不回答。保持指标、日期、粒度和范围完全相同。"
            "保留已有业务名词和缩写，适度调整语序、语气和用词，简洁明确，每题限45字。"
            "只输出JSON对象，键为原始编号，值为改写后的问句。不要输出代码块。"
        )
        content, info = request(
            [
                {"role": "system", "content": instruction},
                {"role": "user", "content": json.dumps(group, ensure_ascii=False)},
            ],
            2500,
        )
        questions = json.loads(content[content.index("{") : content.rindex("}") + 1])
        if set(questions) != set(group) or not all(
            isinstance(q, str) and 3 <= len(q) <= 100 for q in questions.values()
        ):
            raise ValueError("候选项数量或结构不符，未采纳。")
        out.write_text(
            json.dumps({"usage": info, "questions": questions}, ensure_ascii=False), encoding="utf8"
        )
        print(n, info, flush=True)


if __name__ == "__main__":
    main()
