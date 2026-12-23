"""Reference calculations. No imports from agent, no generated SQL or model answers."""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
import csv
import hashlib
import json
import operator
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = ROOT / "reports/sql_outputs"
FIXTURES = {
    "orders": (
        ["日期", "city", "region", "channel", "category", "customer", "amount", "qty", "price", "profit"],
        [
            ["2025-01-03", "北京", "北区", "网店", "家具", "甲", 480, 2, 240, 51],
            ["2025-01-08", "合肥", "南区", "门店", "数码", "乙", 200, 1, 200, -65],
            ["2025-02-01", "合肥", "南区", "网店", "文具", "甲", 90, 3, 30, 14],
            ["2025-02-05", "青岛", "北区", "网店", "家具", "丁", 600, 4, 150, 83],
            ["2025-02-18", "南宁", "南区", "门店", "文具", "丙", 180, 9, 20, 27],
            ["2025-03-04", "合肥", "南区", "门店", "家具", "甲", 270, 1, 270, 69],
            ["2025-03-04", "北京", "北区", "网店", "数码", "丙", 350, 1, 350, 30],
            ["2025-03-07", "青岛", "北区", "门店", "数码", "丁", 160, 2, 80, -4],
        ],
    ),
    "inventory": (
        ["日期", "仓库", "货架", "品种", "入库量", "出库量"],
        [
            ["2024-11-10", "东仓", "A", "茶", 12, 8],
            ["2024-12-02", "东仓", "A", "米", 17, 14],
            ["2024-12-02", "西仓", "B", "茶", 13, 10],
            ["2025-01-10", "东仓", "B", "茶", 9, 19],
            ["2025-02-14", "东仓", "C", "米", 5, 15],
            ["2025-02-26", "西仓", "A", "果", 18, 12],
        ],
    ),
    "staff": (
        ["团队编号", "岗位", "工时", "薪资", "奖金"],
        [
            [1, "开发", 150, 9600, 500],
            [2, "设计", 148, 7200, 600],
            [3, "开发", 86, 5200, 150],
            [1, "测试", 136, 8000, 300],
            [2, "开发", 90, 6700, 550],
            [3, "测试", 122, 7100, 280],
        ],
    ),
}
TEAMS = [[1, "工程", "上海"], [2, "产品", "上海"], [3, "运营", "成都"]]
PERIODS = {"month": 7, "day": 10, "year": 4}
OPS = {"=": operator.eq, ">": operator.gt, "<": operator.lt, ">=": operator.ge, "<=": operator.le}


def condition(spec):
    col, op, raw = re.fullmatch(r"([^<>=]+)(>=|<=|=|<|>)(.+)", spec).groups()
    return col, op, int(raw) if raw.isdigit() else raw


def aggregate(source, ex):
    fields, rows = FIXTURES[source]
    groups = defaultdict(list)
    dim = ex.get("by")
    for values in rows:
        row = dict(zip(fields, values))
        if source == "staff":
            _, row["department"], row["city"] = next(t for t in TEAMS if t[0] == row["团队编号"])
        if "cond" in ex:
            key, op, val = condition(ex["cond"])
            if not OPS[op](row[key], val):
                continue
        group = row["日期"][: PERIODS[dim]] if dim in PERIODS else row.get(dim)
        groups[group].append(row.get(ex["key"]))

    def reduce(values):
        return {
            "sum": sum,
            "min": min,
            "max": max,
            "avg": lambda a: sum(a) / len(a),
            "count": len,
            "distinct": lambda a: len(set(a)),
        }[ex["agg"]](values)

    pairs = [(g, reduce(v)) for g, v in groups.items()]
    if dim in PERIODS and ex.get("limit", 50) == 50:
        pairs.sort()
    else:
        sign = 1 if ex.get("order") == "asc" else -1
        pairs.sort(key=lambda p: (sign * p[1], p[0]))
    return [({"dimension": g} if dim else {}) | {"result": v} for g, v in pairs[: ex.get("limit", 50)]]


class Reference:
    def __init__(self):
        files = json.loads((SNAPSHOT / "manifest.json").read_text(encoding="utf-8-sig"))["files"]
        self.digests = {}

        def read(name):
            raw = (SNAPSHOT / name).read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if files[name].get("sha256") != digest:
                raise ValueError(f"快照校验失败 {name}")
            self.digests[name] = digest
            return list(csv.DictReader(raw.decode("utf-8-sig").splitlines()))

        self.daily = {r["dt"]: r for r in read("analysis_metrics_daily.csv")}
        self.full = read("analysis_metrics_overview.csv")[0]
        self.flags = {
            r["dt"]
            for r in read("analysis_data_quality_daily.csv")
            if r["quality_status"] != "normal" or r["review_window"] not in ("normal", "not_flagged")
        }

    def growth(self, target):
        day = date.fromisoformat(target if len(target) == 10 else target + "-01")
        base = (day - timedelta(days=1)).isoformat()[: len(target)]
        periods = [[k for k in self.daily if k.startswith(t)] for t in (base, target)]

        def total(ds):
            return sum(Decimal(self.daily[k]["gmv"]) for k in ds)

        def rate(before, after):
            return float(round(100 * (after - before) / before, 2)) if before else None

        sums = [total(period) for period in periods]
        clean = [[k for k in period if k not in self.flags] for period in periods]
        return {
            "periods": [base, target],
            "gmv": list(map(float, sums)),
            "change": rate(*sums),
            "flags": sorted(self.flags.intersection(sum(periods, []))),
            "daily": rate(*(n / len(p) for n, p in zip(sums, periods))),
            "adjusted": rate(*(total(p) / len(p) for p in clean)) if all(clean) else None,
        }

    def resolve(self, source, ex):
        kind = ex["kind"]
        if kind == "metric":
            key, day = ex["key"], ex.get("date")
            if ex.get("end"):
                return {
                    "value": float(
                        sum(Decimal(r["gmv"]) for d, r in self.daily.items() if day <= d <= ex["end"])
                    )
                }
            row = self.daily[day] if day else self.full
            if key == "avg_frequency":
                return {"value": round(int(row["orders"]) / int(row["paying_users"]), 4)}
            value = row["purchase_users" if day and key == "paying_users" else key]
            return {"value": float(value) if value not in ("", "NULL") else None}
        if kind == "growth":
            return self.growth(ex["target"])
        if kind == "rank":
            sign = 1 if ex["asc"] else -1
            dates = sorted(
                [k for k in self.daily if k.startswith(ex["month"])],
                key=lambda k: (sign * Decimal(self.daily[k]["gmv"]), k),
            )
            return {"rows": [{"dt": d, "gmv": float(self.daily[d]["gmv"])} for d in dates[: ex["n"]]]}
        if kind in {"aggregate", "share", "change", "statistics"}:
            rows = aggregate(source, ex)
            result = {"rows": rows}
            if kind == "statistics":
                result.update(
                    count=aggregate(source, ex | {"agg": "count", "key": "*"}),
                    avg=aggregate(source, ex | {"agg": "avg"}),
                )
            if kind in {"share", "change"}:
                total = aggregate(source, ex | {"by": None})[0]["result"]
                values = [r["result"] for r in rows]
                if kind == "share":
                    percentages = [v * 100 / total for v in values]
                else:
                    percentages = [None] + [
                        (v - u) * 100 / u if u > 0 else None for u, v in zip(values, values[1:])
                    ]
                result.update(total=total, percentages=percentages)
            return result
        if kind in {"retrieve", "guard", "unavailable"}:
            return ex
        raise ValueError(kind)
