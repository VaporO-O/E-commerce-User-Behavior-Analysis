"""Reviewed, version-controlled commerce vocabulary shared by tools and retrieval."""
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent


def load(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


METRICS = load("metrics.json")
TERMS = load("terms.json")
EXAMPLES = load("examples.json")
ALIASES = {word.lower(): key for key, spec in METRICS.items()
           for word in (key, spec["name"], *spec["aliases"])}
TERM_KEYS = {word.lower(): key for key, spec in TERMS.items()
             for word in (spec["title"], *spec["aliases"])}


def pattern(words):
    return re.compile("|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)), re.I)


METRIC_PATTERN = pattern(ALIASES)
TERM_PATTERN = pattern(TERM_KEYS)


def metric_ids(question):
    return list(dict.fromkeys(ALIASES[m[0].lower()] for m in METRIC_PATTERN.finditer(question)))


def term_ids(question):
    return list(dict.fromkeys(TERM_KEYS[m[0].lower()] for m in TERM_PATTERN.finditer(question)))


def normalize(question):
    """Use the vocabulary of the existing dialogue resolver. Keep conversion paths explicit."""
    def replace(match):
        word = match[0]
        key = ALIASES[word.lower()]
        if key in {"view_to_cart_rate", "view_to_purchase_rate", "cart_to_purchase_rate", "strict_conversion"}:
            return word
        if key == "aov":
            return "客单价" if word.lower() != "aov" else word
        if word.lower() == key and key in {"gmv", "arppu"}:
            return word
        return METRICS[key]["name"]
    return METRIC_PATTERN.sub(replace, question)
