"""Measure retrieval alone, without the SQL intent router, provider or generated answers."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
from agent.knowledge import index


def evaluate():
    corpus = index()
    cases = json.loads((ROOT / "evals/knowledge.json").read_text(encoding="utf-8"))
    count = negatives = abstained = top1 = 0
    recall = 0
    failures = []
    for question, expected in cases:
        ids = [item["id"] for item in corpus.search(question, 3)]
        if expected:
            count += 1
            top1 += int(bool(ids) and ids[0] in expected)
            recall += len(set(expected) & set(ids)) / len(expected)
        else:
            negatives += 1
            abstained += int(not ids)
        if set(expected) - set(ids) or (not expected and ids):
            failures.append({"question": question, "expected": expected, "actual": ids})
    return {"version": corpus.version, "entries": len(corpus.entries), "cases": count,
            "top1_hits": top1, "macro_recall@3": round(recall/count, 4),
            "negatives": negatives, "abstained": abstained, "misses": failures}


if __name__ == "__main__":
    print(json.dumps(evaluate(), ensure_ascii=False, indent=2))
