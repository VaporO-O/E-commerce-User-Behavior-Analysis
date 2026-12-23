"""Build the read-only workbench view from local benchmark artifacts, without inference."""

import argparse
import json
from pathlib import Path

from ..runner import compare, summary
from .dataset import load, HERE, ROOT


def build(folder):
    def read(name):
        return json.loads((folder / name).read_text(encoding="utf8"))

    bank, digest = load()
    before, after, paid = [read(name + ".json") for name in ("before", "after", "model")]
    ids = {c["id"]: c for c in bank}
    for report, group, engine in [
        (before, "development", "offline"),
        (after, "all", "offline"),
        (paid, "dev", "model_plan"),
    ]:
        rows = report["cases"]
        expected = {
            i
            for i, c in ids.items()
            if group == "all"
            or (group == "development" and c["split"] != "test")
            or (group == "dev" and c["split"] == "dev" and c["suite"] == "sql")
        }
        observed = {r["id"] for r in rows}
        if (
            report["dataset"] != digest
            or report["engine"] != engine
            or not observed
            or len(observed) != len(rows)
            or not observed <= expected
            or (group != "dev" and observed != expected)
            or any(r["split"] != ids[r["id"]]["split"] for r in rows)
        ):
            raise ValueError("题库、评分范围或引擎不匹配")
    dev = [c for c in after["cases"] if c["split"] != "test"]
    diff = compare(before, after | {"cases": dev})
    generation = json.loads((HERE / "generation.json").read_text(encoding="utf8"))
    failed = [
        c | {"engine": report["engine"]}
        for report in (paid, after)
        for c in report["cases"]
        if c["status"] == "fail"
    ]
    return {
        "created": after["created"],
        "dataset": digest,
        "review": after["human_review"],
        "turns": sum(len(c["turns"]) for c in bank),
        "summary": after["summary"],
        "suites": after["suites"],
        "splits": after["splits"],
        "before": before["summary"],
        "development": summary(dev),
        "delta": diff,
        "generation_tokens": sum(b["reported_tokens"] for b in generation["batches"]),
        "model": paid["summary"] | {k: paid[k] for k in ("model", "tokens", "calls")},
        "experiments": after["experiments"],
        "failures": failed,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--folder", type=Path, default=ROOT / "reports/evaluation/benchmark")
    args = parser.parse_args()
    result = build(args.folder)
    (args.folder / "summary.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    print(result["delta"])


if __name__ == "__main__":
    main()
