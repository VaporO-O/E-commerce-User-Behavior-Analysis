"""Check the frozen question bank and construct per-turn independent references."""

from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import unicodedata

from .truth import Reference, ROOT, FIXTURES, TEAMS

HERE = Path(__file__).parent
COUNTS = {"business": 40, "sql": 50, "rag": 40, "memory": 30, "planning": 25, "robustness": 15}
SPLITS = {"dev": 120, "validation": 40, "test": 40}
KINDS = {
    "business": {"metric", "unavailable"},
    "sql": {"aggregate"},
    "rag": {"retrieve"},
    "memory": {"rank", "aggregate", "metric"},
    "planning": {"growth", "statistics", "share", "change"},
    "robustness": {"guard"},
}


def normalized(text):
    return re.sub(r"[^a-z0-9一-龥]", "", unicodedata.normalize("NFKC", text).lower())


def validate(cases):
    ids, seen, families, templates = set(), set(), {}, {}
    for c in cases:
        name, suite, split = c["id"], c["suite"], c["split"]
        if name in ids or suite not in COUNTS or split not in SPLITS or not c["family"]:
            raise ValueError(f"{name} 编号重复或分组无效")
        ids.add(name)
        if families.setdefault(c["family"], split) != split:
            raise ValueError(f"{name} 问题族跨集合")
        if len(c["turns"]) != (3 if suite == "memory" else 1):
            raise ValueError(f"{name} 轮数错误")
        if c["source"] not in {"commerce", "catalog", *FIXTURES} or c["difficulty"] not in {
            "easy",
            "medium",
            "hard",
        }:
            raise ValueError(f"{name} 条目类型错误")
        for t in c["turns"]:
            if not t["question"].strip() or t["expect"]["kind"] not in KINDS[suite]:
                raise ValueError(f"{name} 题目或评分器无效")
        text = "|".join(normalized(t["question"]) for t in c["turns"])
        if text in seen:
            raise ValueError(f"{name} 题面重复")
        seen.add(text)
        if templates.setdefault(re.sub(r"[0-9]+", "#", text), split) != split:
            raise ValueError(f"{name} 数字替换模板跨集合")
    if Counter(c["suite"] for c in cases) != COUNTS or Counter(c["split"] for c in cases) != SPLITS:
        raise ValueError("题库配额不一致")


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def load():
    cases = [json.loads(line) for line in (HERE / "cases.jsonl").read_text(encoding="utf8").splitlines()]
    validate(cases)
    ref = Reference()
    for case in cases:
        for t in case["turns"]:
            t["truth"] = ref.resolve(case["source"], t["expect"])
    return cases, fingerprint([cases, ref.digests, FIXTURES, TEAMS])


def review(cases):
    old = json.loads((ROOT / "evals/business_questions.json").read_text(encoding="utf8"))["cases"]
    legacy = [c["question"] for c in old]
    legacy += [q for q, _ in json.loads((ROOT / "evals/knowledge.json").read_text(encoding="utf8"))]
    from evals.business import sql_cases

    legacy += [s[1] for s in sql_cases()]

    def grams(text):
        text = re.sub(r"\d+", "#", normalized(text))
        return {text[i : i + 2] for i in range(len(text) - 1)}

    prior = [("legacy", q, grams(q)) for q in legacy]
    warnings = []
    for c in cases:
        text = " ".join(t["question"] for t in c["turns"])
        tokens = grams(text)
        for split, other, bag in prior:
            if split != c["split"] and len(tokens & bag) / max(1, len(tokens | bag)) >= 0.66:
                warnings.append({"case": c["id"], "question": text, "similar": other, "from": split})
        prior.append((c["split"], text, tokens))
    return warnings
