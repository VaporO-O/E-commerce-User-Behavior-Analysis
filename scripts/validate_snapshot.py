#!/usr/bin/env python
"""Independently reconcile published SQL results against the raw sample.

This checker does not query MySQL or import the production SQL/Agent calculators.
Money is computed in integer cents; ordered funnels use a chronological state
machine, including the SQL contract that equal timestamps may advance a stage.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def rounded(numerator, denominator=1, places=2):
    if not denominator:
        return None
    return (Decimal(int(numerator)) / Decimal(int(denominator))).quantize(
        Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def clean_sample(path: Path):
    frame = pd.read_csv(path, dtype=str, keep_default_na=False, na_filter=False)
    raw_rows = len(frame)
    frame["event_time"] = pd.to_datetime(frame["event_time"], format="%Y-%m-%d %H:%M:%S UTC", errors="coerce")
    for name in ("product_id", "category_id", "user_id"):
        frame[name] = pd.to_numeric(frame[name], errors="raise")
    frame["price"] = frame["price"].map(lambda v: int(Decimal(v).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100))
    frame = frame.drop_duplicates()
    frame = frame.loc[(frame["event_time"] >= "2019-10-01") & (frame["event_time"] < "2019-12-01")
                      & frame["event_type"].isin(("view", "cart", "remove_from_cart", "purchase"))
                      & (frame["price"] > 0)].copy()
    for name in ("category_code", "brand", "user_session"):
        frame[name] = frame[name].str.strip().replace("", "unknown")
    frame["dt"] = frame["event_time"].dt.normalize()
    return frame, raw_rows


def ordered_funnel(frame, key):
    steps = {"view": 1, "cart": 2, "purchase": 3}
    selected = frame.loc[frame["event_type"].isin(steps), [key, "event_time", "event_type"]].copy()
    if key == "user_session":
        selected = selected.loc[selected[key] != "unknown"]
    selected["step"] = selected["event_type"].map(steps)
    # Equal-time view/cart/purchase events satisfy the existing >= definition.
    selected.sort_values(["event_time", "step"], inplace=True)
    states = {}
    for identity, step in selected[[key, "step"]].itertuples(index=False, name=None):
        current = states.get(identity, 0)
        if step == current + 1:
            states[identity] = step
    return [sum(value >= step for value in states.values()) for step in (1, 2, 3)]


def validate(sample: Path, results: Path) -> dict:
    manifest = json.loads((results / "manifest.json").read_text(encoding="utf-8-sig"))
    checks = []

    def check(name, actual, expected):
        if actual == "":
            actual = None
        if isinstance(expected, (int, Decimal)) and not isinstance(expected, bool) and actual is not None:
            try:
                actual = Decimal(str(actual))
            except Exception:
                pass
        checks.append({"name": name, "passed": actual == expected,
                       "actual": actual, "expected": expected})

    def rows(name):
        with (results / (name + ".csv")).open(encoding="utf-8-sig", newline="") as stream:
            return list(csv.DictReader(stream))

    def fields(prefix, actual, expected):
        for key, value in expected.items():
            check(prefix + "/" + key, actual.get(key), value)

    print("Independently cleaning the raw sample...", flush=True)
    clean, raw_rows = clean_sample(sample)
    buyers = clean.loc[clean["event_type"] == "purchase"]
    first_day = clean.groupby("user_id")["dt"].min()
    total_users = int(clean["user_id"].nunique())
    paying_users = int(buyers["user_id"].nunique())
    orders = int(buyers["user_session"].nunique())
    cents = int(buyers["price"].sum())
    repeat = int((buyers.groupby("user_id")["user_session"].nunique() >= 2).sum())
    days = int(clean["dt"].nunique())
    check("provenance/sample_sha256", manifest["source"].get("sha256"), digest(sample))
    check("provenance/data_recomputed", manifest.get("data_recomputed"), True)
    fields("source", manifest["source"], {"raw_rows": raw_rows, "clean_rows": len(clean), "users": total_users})
    for name, info in manifest["files"].items():
        path = results / name
        if info.get("sha256"):
            check("checksum/" + name, digest(path) if path.is_file() else None, info["sha256"])
    overview = rows("analysis_metrics_overview")
    check("overview/row_count", len(overview), 1)
    fields("overview", overview[0], {
        "active_days": days, "total_users": total_users, "paying_users": paying_users,
        "paying_user_rate": rounded(paying_users, total_users, 4), "orders": orders,
        "gmv": rounded(cents, 100), "avg_daily_gmv": rounded(cents, 100 * days),
        "aov": rounded(cents, 100 * orders), "arppu": rounded(cents, 100 * paying_users),
        "repeat_buyers": repeat, "repurchase_rate": rounded(repeat, paying_users, 4)})
    for row in rows("analysis_event_distribution"):
        events = clean.loc[clean["event_type"] == row["event_type"]]
        fields("events/" + row["event_type"], row, {"events": len(events),
               "users": int(events["user_id"].nunique()), "sessions": int(events["user_session"].nunique())})
    print("Checking chronological user and session funnels...", flush=True)
    funnels = {}
    for key, table, column in (("user_id", "analysis_funnel_user", "users"),
                               ("user_session", "analysis_funnel_session", "sessions")):
        counts = ordered_funnel(clean, key)
        funnels[key] = counts
        found = {row["stage"]: row for row in rows(table)}
        for index, stage in enumerate(("view", "cart_after_view", "purchase_after_cart")):
            fields(table + "/" + stage, found.get(stage, {}), {
                column: counts[index], "view_to_stage_rate": rounded(counts[index], counts[0], 4),
                "previous_stage_rate": rounded(counts[index], counts[index - 1] if index else counts[0], 4)})
    for row in rows("analysis_funnel_overview"):
        users = int(clean.loc[clean["event_type"] == row["stage"], "user_id"].nunique())
        fields("unordered/" + row["stage"], row, {"users": users, "share_of_all_users": rounded(users, total_users, 4)})
    print("Checking every day's KPIs and data-quality inputs...", flush=True)
    daily = {row["dt"]: row for row in rows("analysis_metrics_daily")}
    quality = {row["dt"]: row for row in rows("analysis_data_quality_daily")}
    check("daily/day_count", len(daily), days)
    check("quality/day_count", len(quality), days)
    for day, group in clean.groupby("dt"):
        label = str(day.date())
        purchase = group.loc[group["event_type"] == "purchase"]
        counts = {event: int(group.loc[group["event_type"] == event, "user_id"].nunique()) for event in ("view", "cart", "purchase")}
        dau, amount, n_orders = int(group["user_id"].nunique()), int(purchase["price"].sum()), int(purchase["user_session"].nunique())
        expected = {"dau": dau, "new_users": int((first_day == day).sum()), "events": len(group),
                    "view_users": counts["view"], "cart_users": counts["cart"], "purchase_users": counts["purchase"],
                    "orders": n_orders, "gmv": rounded(amount, 100), "aov": rounded(amount, 100 * n_orders),
                    "arppu": rounded(amount, 100 * counts["purchase"]), "paying_user_rate": rounded(counts["purchase"], dau, 4),
                    "add_cart_rate": rounded(counts["cart"], dau, 4), "view_to_cart_rate": rounded(counts["cart"], counts["view"], 4),
                    "cart_to_purchase_rate": rounded(counts["purchase"], counts["cart"], 4),
                    "view_to_purchase_rate": rounded(counts["purchase"], counts["view"], 4)}
        fields("daily/" + label, daily.get(label, {}), expected)
        fields("quality/" + label, quality.get(label, {}), {
            **{k: expected[k] for k in ("events", "purchase_users", "orders", "gmv", "aov")},
            "active_users": dau, "purchase_events": len(purchase)})
    print("Checking cohort retention and RFM totals...", flush=True)
    activity = clean[["user_id", "dt"]].drop_duplicates().copy()
    activity["cohort"] = activity["user_id"].map(first_day)
    activity["offset"] = (activity["dt"] - activity["cohort"]).dt.days
    sizes = first_day.value_counts()
    counts = activity.groupby(["cohort", "offset"]).size()
    retention = rows("analysis_retention_cohort_summary")
    check("retention/cohort_count", len(retention), len(sizes))
    for row in retention:
        cohort = pd.Timestamp(row["cohort_date"])
        size = int(sizes.get(cohort, 0))
        expected = {"cohort_users": size}
        for offset in (1, 7, 30):
            retained = int(counts.get((cohort, offset), 0))
            expected[f"d{offset}_users"] = retained
            expected[f"d{offset}_retention"] = rounded(retained, size, 4) if cohort + pd.Timedelta(days=offset) <= clean["dt"].max() else None
        fields("retention/" + row["cohort_date"], row, expected)
    rfm = rows("analysis_rfm_segment_summary")
    check("rfm/buyers_reconcile", sum(int(row["users"]) for row in rfm), paying_users)
    check("rfm/gmv_reconcile", sum(Decimal(row["segment_monetary"]) for row in rfm), rounded(cents, 100))
    stats = Counter(check["name"].split("/")[0] for check in checks)
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "passed": all(c["passed"] for c in checks),
            "sample": str(sample.resolve()), "sample_sha256": digest(sample), "run_id": manifest.get("run_id"),
            "checks_run": len(checks), "checks_by_category": dict(stats), "checks": checks,
            "independent_values": {"raw_rows": raw_rows, "clean_rows": len(clean), "users": total_users,
                "paying_users": paying_users, "gmv": rounded(cents, 100), "funnels": funnels},
            "scope": "Raw-sample cleaning, KPI overview and every day, ordered/unordered funnels, cohort D1/D7/D30, quality input counts, RFM aggregate totals and published file hashes. RFM individual assignment, quality threshold classification and model predictions are not independently reimplemented."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=Path, default=ROOT / "data/sample/user_behavior_sample.csv")
    parser.add_argument("--results-dir", type=Path, default=ROOT / "reports/sql_outputs")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "reports/evaluation")
    args = parser.parse_args()
    report = validate(args.sample, args.results_dir)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "data_reconciliation.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    failed = [check for check in report["checks"] if not check["passed"]]
    lines = ["# 原始样本与 SQL 结果独立核对", "", f"状态：{'通过' if report['passed'] else '失败'}；{report['checks_run']} 项检查，{len(failed)} 项失败。", "",
             f"生成时间（UTC）：{report['generated_at']}；快照：`{report['run_id']}`。", "",
             "直接读取原始样本，以 Python 独立清洗并计算金额、人数、逐日指标、留存和漏斗；金额使用整数分，漏斗使用按时间推进的状态机。未复用生产 SQL 或 Agent 计算函数。", "",
             "核对范围包括清洗行数、全期及每日 KPI、用户/会话有序漏斗、无序人数、各 cohort D1/D7/D30、质量表输入统计、RFM 总人数和总金额、文件校验值。未独立重建 RFM 个体分层、质量分类阈值或流失模型。", "",
             "| 类别 | 检查数 |", "|---|---:|", *[f"| {name} | {count} |" for name, count in report["checks_by_category"].items()], "",
             "复现：`python scripts/validate_snapshot.py`。逐项预期值与实际值见同目录 `data_reconciliation.json`。"]
    lines.extend(f"\n- 失败：{c['name']}；实际 {c['actual']}，预期 {c['expected']}" for c in failed)
    (args.out_dir / "data_reconciliation.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Independent checks: {report['checks_run'] - len(failed)}/{report['checks_run']} passed", flush=True)
    return int(not report["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
