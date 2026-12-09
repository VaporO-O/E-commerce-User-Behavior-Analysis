#!/usr/bin/env python
"""Publish analysis and A/B planning from a verified CSV snapshot.

Legacy files can supply a clearly labelled historical baseline. They never
refresh current charts. Synthetic snapshots are allowed only in an isolated
output directory and never count as real-data recomputation or an experiment.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import NormalDist

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "reports" / "current_analysis"
REQUIRED = (
    "analysis_funnel_user.csv", "analysis_funnel_session.csv",
    "analysis_metrics_overview.csv", "analysis_metrics_daily.csv",
    "analysis_data_quality_daily.csv",
    "analysis_retention_cohort_summary.csv", "analysis_rfm_segment_summary.csv",
)
REQUIRED_COLUMNS = {
    "analysis_funnel_user.csv": {"stage", "users"},
    "analysis_funnel_session.csv": {"stage", "sessions"},
    "analysis_metrics_overview.csv": {"gmv", "paying_users", "orders", "aov", "arppu", "repurchase_rate"},
    "analysis_metrics_daily.csv": {"dt", "gmv", "purchase_users"},
    "analysis_data_quality_daily.csv": {"dt", "quality_status"},
    "analysis_retention_cohort_summary.csv": {"cohort_date", "cohort_users", "d1_users", "d7_users", "d30_users"},
    "analysis_rfm_segment_summary.csv": {"user_segment", "users", "segment_monetary"},
}


def read_table(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_json(path: Path, value: dict) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def sample_size(baseline: float, mde: float = 0.02, alpha: float = 0.05,
                power: float = 0.80) -> int:
    """Equal-size, two-sided normal approximation for two proportions."""
    target = baseline + mde
    if not (0 < baseline < target < 1 and 0 < alpha < 1 and 0.5 < power < 1):
        raise ValueError("Baseline and target must be in (0, 1); MDE is an absolute increase.")
    average = (baseline + target) / 2
    za = NormalDist().inv_cdf(1 - alpha / 2)
    zb = NormalDist().inv_cdf(power)
    numerator = za * math.sqrt(2 * average * (1 - average))
    numerator += zb * math.sqrt(baseline * (1 - baseline) + target * (1 - target))
    return math.ceil((numerator / mde) ** 2)


def _verified_tables(results_dir: Path, manifest: dict) -> tuple[dict, list[str]]:
    tables, issues = {}, []
    for name in REQUIRED:
        info = manifest.get("files", {}).get(name, {})
        path = results_dir / name
        if not path.is_file():
            issues.append(f"缺少 {name}")
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if not info.get("sha256") or digest != info["sha256"]:
            issues.append(f"{name} 未通过 manifest 内容校验")
            continue
        try:
            rows = read_table(path)
            if not rows:
                raise ValueError("empty table")
            if not REQUIRED_COLUMNS[name].issubset(rows[0]):
                raise ValueError("required columns missing")
            if info.get("row_count") != len(rows):
                raise ValueError("row count mismatch")
            tables[name] = rows
        except (OSError, UnicodeError, csv.Error, ValueError) as exc:
            issues.append(f"{name} 无法读取：{type(exc).__name__}")
    return tables, issues


def _funnel(rows: list[dict], count_column: str) -> list[int]:
    stages = {r["stage"]: int(r[count_column]) for r in rows}
    counts = [stages[stage] for stage in ("view", "cart_after_view", "purchase_after_cart")]
    if not (counts[0] > 0 and counts[0] >= counts[1] >= counts[2] >= 0):
        raise ValueError("Invalid ordered funnel counts")
    return counts


def weighted_retention(rows: list[dict], observation_end: str) -> dict:
    """Weight eligible cohorts by users, never average rounded cohort rates."""
    end = datetime.strptime(observation_end, "%Y-%m-%d").date()
    result = {}
    for day in (1, 7, 30):
        eligible = [row for row in rows
                    if datetime.strptime(row["cohort_date"], "%Y-%m-%d").date() + timedelta(days=day) <= end]
        denominator = sum(int(row["cohort_users"]) for row in eligible)
        numerator = sum(int(row[f"d{day}_users"]) for row in eligible)
        if numerator < 0 or numerator > denominator:
            raise ValueError("Retained users must be within the eligible cohort population")
        result[f"d{day}"] = {"cohorts": len(eligible), "eligible_users": denominator,
                              "retained_users": numerator,
                              "rate": numerator / denominator if denominator else None}
    return result


def _baseline_funnel(baseline_dir: Path | None) -> tuple[list[int] | None, str]:
    if baseline_dir is None:
        return None, "未提供历史快照目录，不自动推断旧值。"
    try:
        directory = Path(baseline_dir)
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8-sig"))
        path = directory / "analysis_funnel_user.csv"
        checksum = manifest["files"][path.name]["sha256"]
        if hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            raise ValueError("Historical checksum mismatch")
        return _funnel(read_table(path), "users"), str(directory.resolve())
    except (OSError, ValueError, KeyError, TypeError):
        return None, "历史快照缺失或校验未通过，不生成新旧差异。"


def _plots(out_dir: Path, users: list[int], sessions: list[int], daily: list[dict]) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({"figure.facecolor": "white", "axes.spines.top": False,
                         "axes.spines.right": False, "font.size": 10})
    fig, axes = plt.subplots(1, 2, figsize=(10, 4), layout="constrained")
    for ax, counts, label in zip(axes, (users, sessions), ("User funnel", "Session funnel")):
        bars = ax.bar(["View", "Cart after view", "Purchase after cart"], counts,
                      color=["#2A6F97", "#468FAF", "#89C2D9"])
        ax.bar_label(bars, labels=[f"{n:,}" for n in counts], padding=3)
        ax.set_ylim(0, max(counts) * 1.18)
        ax.set_title(label + " | corrected event order")
        ax.tick_params(axis="x", labelsize=9)
    fig.savefig(out_dir / "funnel.png", dpi=160)
    plt.close(fig)
    rows = sorted(daily, key=lambda row: row["dt"])
    dates = [datetime.strptime(row["dt"], "%Y-%m-%d") for row in rows]
    fig, axes = plt.subplots(2, 1, figsize=(10, 6), sharex=True, layout="constrained")
    axes[0].plot(dates, [float(row["gmv"]) for row in rows], color="#2A6F97")
    axes[0].set_ylabel("GMV")
    axes[1].plot(dates, [int(row["purchase_users"]) for row in rows], color="#E07A5F")
    axes[1].set_ylabel("Purchasing users")
    for ax in axes:
        ax.grid(axis="y", color="#E8EAED")
    axes[0].set_title("Daily observed metrics | correlation does not establish causation")
    fig.savefig(out_dir / "daily_trend.png", dpi=160)
    plt.close(fig)


def sync_analysis(results_dir: Path = ROOT / "reports" / "sql_outputs",
                  out_dir: Path = DEFAULT_OUTPUT, *, mde: float = 0.02,
                  alpha: float = 0.05, power: float = 0.80,
                  baseline_dir: Path | None = None) -> dict:
    results_dir, out_dir = Path(results_dir).resolve(), Path(out_dir).resolve()
    try:
        manifest = json.loads((results_dir / "manifest.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        manifest = {"status": "unavailable", "files": {}}
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files", {}), dict):
        manifest = {"status": "unavailable", "files": {}}
    source = manifest.get("source") or {}
    if not isinstance(source, dict):
        source = {}
    synthetic = (manifest.get("status") == "synthetic_fixture"
                 or bool(source.get("synthetic")) or source.get("kind") == "synthetic_fixture")
    if synthetic and (out_dir == DEFAULT_OUTPUT.resolve() or DEFAULT_OUTPUT.resolve() in out_dir.parents):
        raise ValueError("Synthetic data must use an isolated --out-dir, never reports/current_analysis.")
    tables, issues = _verified_tables(results_dir, manifest)
    verified = (
        not synthetic and manifest.get("status") == "snapshot"
        and manifest.get("data_recomputed") is True
        and isinstance(manifest.get("validation"), dict)
        and manifest["validation"].get("passed") is True
        and not issues
        and bool(manifest.get("metric_version"))
        and all(manifest.get("files", {}).get(name, {}).get("status") == "snapshot"
                and manifest["files"][name].get("metric_version") == manifest["metric_version"] for name in REQUIRED)
    )
    status = "synthetic_fixture" if synthetic else ("snapshot" if verified else "legacy_snapshot")
    users = sessions = None
    baseline = None
    try:
        if "analysis_funnel_user.csv" in tables:
            users = _funnel(tables["analysis_funnel_user.csv"], "users")
            baseline = users[1] / users[0]
        if "analysis_funnel_session.csv" in tables:
            sessions = _funnel(tables["analysis_funnel_session.csv"], "sessions")
    except (KeyError, ValueError, TypeError) as exc:
        issues.append(f"漏斗字段或单调性校验失败：{type(exc).__name__}")
        verified = False
        status = "synthetic_fixture" if synthetic else "unavailable"
        baseline = None
    if not tables:
        status = "synthetic_fixture" if synthetic else "unavailable"
    planned_n, target, planning_error = None, None, None
    if baseline is not None:
        target = baseline + mde
        try:
            planned_n = sample_size(baseline, mde, alpha, power)
        except ValueError as exc:
            planning_error = str(exc)
    source_files = [{"file": name, "sha256": manifest.get("files", {}).get(name, {}).get("sha256")}
                    for name in REQUIRED if name in tables]
    date_range = manifest.get("date_range") or source.get("date_range") or {}
    retention = {}
    if "analysis_retention_cohort_summary.csv" in tables and date_range.get("end"):
        try:
            retention = weighted_retention(tables["analysis_retention_cohort_summary.csv"], date_range["end"])
        except (ValueError, KeyError, TypeError):
            issues.append("留存 cohort 日期或人数无效，未生成加权留存。")
            verified = False
            status = "synthetic_fixture" if synthetic else "unavailable"
    design = {
        "status": status, "data_recomputed": verified,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_generated_at": manifest.get("generated_at"),
        "metric_version": manifest.get("metric_version"),
        "baseline": baseline, "target_rate": target, "mde": mde,
        "alpha": alpha, "power": power, "n_per_arm": planned_n,
        "source_files": source_files,
        "baseline_definition": "严格用户漏斗 cart_after_view / view；全观察期用户口径",
        "experiment_unit": "user", "allocation": "50/50",
        "method": "two-sided two-proportion normal approximation",
        "is_experiment_result": False, "planning_error": planning_error,
        "issues": issues,
        "warning": ("仅为实验规划，未实施随机实验，不能作为提升效果。" if verified else
                    "尚无修复后真实基线；以下数值仅用于历史快照说明或合成样例验证，正式实验前须重算。"),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json(out_dir / "ab_design.json", design)
    label = {"snapshot": "修复后真实数据快照", "legacy_snapshot": "历史快照，待重算",
             "synthetic_fixture": "合成样例，仅验证流程", "unavailable": "结果不可用"}[status]
    baseline_text = f"{baseline:.6%}（{users[1]:,} / {users[0]:,}）" if baseline is not None else "不可用"
    design_md = ["# A/B 实验规划\n", f"状态：**{label}**。\n", design["warning"], "",
                 f"- 基线：{baseline_text}", f"- 口径：{design['baseline_definition']}",
                 f"- 目标：{target:.6%}" if target is not None else "- 目标：不可用",
                 f"- MDE：绝对提升 {mde * 100:g} 个百分点", f"- 双侧 α：{alpha}；功效：{power}",
                 f"- 每组计划样本量：{planned_n:,}" if planned_n else "- 每组计划样本量：不可用",
                 "- 随机化单位：用户；分配比例：50/50", "",
                 "样本量采用双侧两比例正态近似，不包含多重检验、聚类或流失修正。",
                 "历史观察期转化率与实验观测窗口必须对齐；上线前应验证基线适用性。",
                 "这里没有实验分组、观测提升或显著性结论。"]
    if planning_error:
        design_md.extend(["", f"无法规划：{planning_error}"])
    (out_dir / "ab_design.md").write_text("\n".join(design_md) + "\n", encoding="utf-8")
    report = ["# 当前分析结果\n", f"状态：**{label}**。\n", design["warning"], "",
              f"数据生成时间：{manifest.get('generated_at') or '未知'}；口径版本：{manifest.get('metric_version') or '未知'}。",
              "", f"浏览到加购基线：{baseline_text}。", ""]
    sampling = source.get("sampling") or source.get("sample_summary") or {}
    if not isinstance(sampling, dict):
        sampling = {}
    reproduced = source.get("original_sample_reproduced", sampling.get("original_sample_reproduced"))
    report.extend(["数据来源：", "", f"- 来源类型：{source.get('kind') or '未知'}",
                   f"- 原始样本行数：{source.get('raw_rows', '未知')}；清洗后行数：{source.get('clean_rows', '未知')}；用户数：{source.get('users', '未知')}",
                   f"- 观察窗口：{date_range.get('start', '未知')} 至 {date_range.get('end', '未知')}",
                   f"- 原 1% 用户样本复现：{'已验证' if reproduced is True else ('未复现' if reproduced is False else '未提供验证记录')}", ""])
    if users:
        report.append(f"严格用户漏斗：{users[0]:,} → {users[1]:,} → {users[2]:,}。")
    if sessions:
        report.append(f"严格会话漏斗：{sessions[0]:,} → {sessions[1]:,} → {sessions[2]:,}。")
    old_counts, baseline_note = _baseline_funnel(baseline_dir)
    if verified and old_counts and users:
        report.extend(["", "| 严格用户漏斗阶段 | 历史快照 | 本次重算 | 差值 |", "|---|---:|---:|---:|",
                       *[f"| {stage} | {before:,} | {after:,} | {after - before:+,} |"
                         for stage, before, after in zip(("浏览", "浏览后加购", "加购后购买"), old_counts, users)],
                       "", f"历史对照来源：`{baseline_note}`。这是计算口径修复后的差异，不是业务增长。"])
    else:
        report.extend(["", "新旧漏斗差异：" + ("当前尚无真实重算结果，暂不比较。" if not verified else baseline_note)])
    if retention:
        report.extend(["", "| 加权留存 | 窗口完整的 cohort 数 | 分母用户数 | 留存用户数 | 留存率 |",
                       "|---|---:|---:|---:|---:|"])
        for name, item in retention.items():
            rate_text = f"{item['rate']:.4%}" if item["rate"] is not None else "不可用"
            report.append(f"| {name.upper()} | {item['cohorts']} | {item['eligible_users']:,} | {item['retained_users']:,} | {rate_text} |")
        report.extend(["", "每个 Dn 仅纳入 cohort_date + n 不晚于观察终点的 cohort，按人数汇总分子/分母；不同 Dn 的合格分母可能不同。"])
    if "analysis_rfm_segment_summary.csv" in tables:
        segments = tables["analysis_rfm_segment_summary.csv"]
        total_users = sum(int(row["users"]) for row in segments)
        total_gmv = sum(float(row["segment_monetary"]) for row in segments)
        report.extend(["", "| RFM 分层 | 购买用户数 | 购买用户占比 | 消费额 | 消费额占比 |", "|---|---:|---:|---:|---:|"])
        for row in sorted(segments, key=lambda row: float(row["segment_monetary"]), reverse=True):
            count, amount = int(row["users"]), float(row["segment_monetary"])
            user_share = f"{count / total_users:.2%}" if total_users else "不可用"
            gmv_share = f"{amount / total_gmv:.2%}" if total_gmv else "不可用"
            report.append(f"| {row['user_segment']} | {count:,} | {user_share} | {amount:,.2f} | {gmv_share} |")
        report.extend(["", "RFM 用户占比的分母为购买用户；消费额来自 purchase 事件，并非真实订单事实表。"])
    if verified:
        row = tables["analysis_metrics_overview.csv"][0]
        report.extend(["", "| 指标 | 当前值 |", "|---|---:|",
                       *[f"| {title} | {row[key]} |" for key, title in
                         (("gmv", "GMV"), ("paying_users", "购买用户"), ("orders", "订单代理（购买会话）"),
                          ("aov", "AOV"), ("arppu", "ARPPU"), ("repurchase_rate", "复购率"))], "",
                       "日指标中的购买人数/加购人数是无序人数比，可能超过 100%，不能视为严格路径转化概率。",
                       "质量标记是复核提示，不能证明异常由补录或活动造成。", ""])
        _plots(out_dir, users, sessions, tables["analysis_metrics_daily.csv"])
        report.extend(["![严格漏斗](funnel.png)", "", "![日指标](daily_trend.png)"])
    else:
        # Remove only this script's current charts; stale images must not appear current.
        for name in ("funnel.png", "daily_trend.png"):
            (out_dir / name).unlink(missing_ok=True)
        report.append("未生成当前图表：须在真实数据重算、校验与完整导出后刷新。")
    if issues:
        report.extend(["", "待补齐：", "", *[f"- {issue}" for issue in issues]])
    churn = manifest.get("files", {}).get("churn_high_risk_users.csv", {})
    model_note = "流失模型和召回名单使用独立版本，SQL 重算不会更新模型。"
    if verified and churn.get("metric_version") == "churn-oof-platt-v1" and source.get("sha256") in churn.get("sources", []):
        model_note += " 当前名单已用同一原始样本生成，见[流失模型独立评测](../evaluation/churn_evaluation.md)。"
    report.extend(["", model_note,
                   "", "实验规划见 [ab_design.md](ab_design.md)，结构化参数见 [ab_design.json](ab_design.json)。"])
    (out_dir / "index.md").write_text("\n".join(report) + "\n", encoding="utf-8")
    return design


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-dir", type=Path, default=ROOT / "reports" / "sql_outputs")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--mde", type=float, default=0.02)
    parser.add_argument("--alpha", type=float, default=0.05)
    parser.add_argument("--power", type=float, default=0.80)
    parser.add_argument("--baseline-dir", type=Path, help="Previous manifest+CSV snapshot used for an explicit before/after comparison")
    args = parser.parse_args()
    result = sync_analysis(args.results_dir, args.out_dir, mde=args.mde, alpha=args.alpha, power=args.power, baseline_dir=args.baseline_dir)
    print(json.dumps({"status": result["status"], "data_recomputed": result["data_recomputed"],
                      "out_dir": str(args.out_dir), "baseline": result["baseline"],
                      "n_per_arm": result["n_per_arm"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
