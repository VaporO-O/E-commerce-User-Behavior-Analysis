"""Rebuild the churn holdout evaluation and historical, out-of-fold priority list."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, log_loss, roc_auc_score
from sklearn.model_selection import StratifiedKFold, train_test_split
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.snapshot import ROOT, file_metadata, publish_lock, sha256, utc_now, write_json
from scripts.validate_snapshot import clean_sample

FEATURE_END = pd.Timestamp("2019-11-14")
LABEL_START = pd.Timestamp("2019-11-18")
STUDY_END = pd.Timestamp("2019-11-30")
SEED = 42
LIST_NAME = "churn_high_risk_users.csv"


def cohort(events):
    history = events.loc[events.dt <= FEATURE_END]
    groups = history.groupby("user_id", sort=True)
    features = groups.agg(events=("dt", "size"), active_days=("dt", "nunique"),
                          sessions=("user_session", "nunique"), categories=("category_id", "nunique"),
                          brands=("brand", "nunique"), last_day=("dt", "max"))
    features["recency_days"] = (FEATURE_END - features.pop("last_day")).dt.days
    counts = pd.crosstab(history.user_id, history.event_type)
    for kind in ("view", "cart", "purchase"):
        features[kind] = counts.reindex(columns=[kind], fill_value=0)[kind]
    purchases = history.loc[history.event_type == "purchase"].groupby("user_id")
    features["orders"] = purchases.user_session.nunique()
    features["monetary"] = purchases.price.sum() / 100  # clean_sample uses integer cents
    features["recent_events"] = history.loc[history.dt > FEATURE_END - pd.Timedelta(days=7)].groupby("user_id").size()
    features = features.fillna(0)
    for name, num, den in (("cart_rate", "cart", "view"), ("buy_rate", "purchase", "view"),
                           ("aov", "monetary", "orders"), ("events_per_day", "events", "active_days"),
                           ("recent_ratio", "recent_events", "events")):
        features[name] = features[num].div(features[den].replace(0, np.nan)).fillna(0)
    features["has_purchase"] = (features.purchase > 0).astype(int)
    active = events.loc[events.dt.between(LABEL_START, STUDY_END), "user_id"]
    labels = pd.Series((~features.index.isin(active)).astype(int), index=features.index)
    return features, labels


def survival_intervals(events, end=FEATURE_END):
    """First completed 15-day inactivity spell after first observed activity."""
    days = events.loc[events.dt <= end, ["user_id", "dt"]].drop_duplicates().sort_values(["user_id", "dt"])
    next_day = days.groupby("user_id").dt.shift(-1)
    threshold = days.dt + pd.Timedelta(days=15)
    observed = (threshold <= end) & (next_day.isna() | (next_day > threshold))
    spans = days.groupby("user_id").dt.min().to_frame("entry")
    spans["event_day"] = threshold[observed].groupby(days.loc[observed, "user_id"]).min()
    spans["event"] = spans.event_day.notna()
    spans["days"] = (spans.event_day.fillna(end) - spans.entry).dt.days
    return spans


def score_users(x, y):
    # Fold zero is the pre-specified final test. Other folds only supply honest
    # historical scores for the remaining users in the retrospective list.
    splitter = StratifiedKFold(n_splits=5, shuffle=True, random_state=SEED)
    scores = pd.Series(index=x.index, dtype=float)
    for fold, (pool, test) in enumerate(splitter.split(x, y)):
        train, cal = train_test_split(pool, test_size=.25, random_state=SEED, stratify=y.iloc[pool])
        model = make_pipeline(StandardScaler(), LogisticRegression(class_weight="balanced", max_iter=2000))
        model.fit(x.iloc[train], y.iloc[train])
        calibrator = LogisticRegression(C=1e6)
        calibrator.fit(model.decision_function(x.iloc[cal]).reshape(-1, 1), y.iloc[cal])
        risk = calibrator.predict_proba(model.decision_function(x.iloc[test]).reshape(-1, 1))[:, 1]
        scores.iloc[test] = risk
        if fold == 0:
            target = y.iloc[test]
            raw = model.predict_proba(x.iloc[test])[:, 1]
            evaluation = {
                "split": {"train": len(train), "calibration": len(cal), "test": len(test)},
                "prevalence": float(target.mean()), "roc_auc": roc_auc_score(target, risk),
                "average_precision": average_precision_score(target, risk),
                "brier_before": brier_score_loss(target, raw), "brier_after": brier_score_loss(target, risk),
                "log_loss_before": log_loss(target, raw), "log_loss_after": log_loss(target, risk),
            }
            held_out = pd.DataFrame({"churn": target, "risk": risk, "monetary": x.iloc[test].monetary})
    return scores, held_out, evaluation


def decision_metrics(held_out):
    rows, scenarios = [], []
    base_rate = held_out.churn.mean()
    # Indexed by ascending user_id before the stable sort to resolve score ties.
    for strategy, ranking in (("流失概率", held_out.risk), ("历史消费额 × 流失概率", held_out.monetary * held_out.risk)):
        ordered = held_out.assign(score=ranking).sort_index().sort_values("score", ascending=False, kind="stable")
        for k in (50, 100, 200):
            selected = ordered.head(k)
            n, hits = len(selected), int(selected.churn.sum())
            precision = hits / n
            rows.append({"strategy": strategy, "k": n, "hits": hits, "precision": precision,
                         "recall": hits / int(held_out.churn.sum()), "lift": precision / base_rate})
            if k == 200:
                for rescue in (.02, .05, .10):
                    # Scenario in common currency units per incremental return.
                    margin, cost = 40, 2
                    scenarios.append({"strategy": strategy, "k": n, "rescue_rate": rescue, "margin": margin,
                                      "cost": cost, "net": hits * rescue * margin - n * cost,
                                      "break_even": n * cost / (hits * margin) if hits else None})
    return rows, scenarios


def report_md(r):
    s = r["split"]
    lines = ["# 流失模型独立验证", "",
             f"快照 `{r['run_id']}`，清洗后 {r['clean_rows']:,} 条事件。特征取 10 月 1 日至 11 月 14 日，11 月 18–30 日无活动记为流失。11 月 15–17 日不进入特征或分类标签。",
             "", "## 用户划分与概率校准", "",
             f"预先固定第一个分层折为最终测试集。逻辑回归使用 {s['train']:,} 人训练，另用 {s['calibration']:,} 人拟合 Platt 校准器，最终在独立的 {s['test']:,} 人上评估。三个集合按用户互斥，随机种子 42。同一时期内留出用户，跨时期泛化仍待检验。",
             "", f"测试集流失率 {r['prevalence']:.2%}，ROC AUC {r['roc_auc']:.4f}，平均精确率 AP {r['average_precision']:.4f}。",
             f"Brier 分数由 {r['brier_before']:.4f} 变为 {r['brier_after']:.4f}，对数损失由 {r['log_loss_before']:.4f} 变为 {r['log_loss_after']:.4f}。这两项均越低越好。",
             "", "## 测试集 Top-K", "", "| 排序 | 人数 | 实际流失 | 命中率 | 召回率 | 相对随机提升倍数 |",
             "|---|---:|---:|---:|---:|---:|"]
    for row in r["top_k"]:
        lines.append("| {strategy} | {k} | {hits} | {precision:.2%} | {recall:.2%} | {lift:.2f} |".format(**row))
    lines.extend(["", "## 召回成本与收益情景", "",
                  "假设每触达一人成本 2，每成功挽回一人带来增量贡献毛利 40，两者使用同一货币单位。挽回率以原本会流失的人为分母。净收益 = 实际流失人数 × 假设挽回率 × 40 − 触达人数 × 2。真实增量应通过随机对照实验估计。",
                  "", "| 排序 | 触达人数 | 假设挽回率 | 情景净收益 | 盈亏平衡挽回率 |", "|---|---:|---:|---:|---:|"])
    for row in r["scenarios"]:
        threshold = row["break_even"]
        balance = f"{threshold:.2%}" if threshold is not None else "无有限解"
        lines.append(f"| {row['strategy']} | {row['k']} | {row['rescue_rate']:.0%} | {row['net']:.2f} | {balance} |")
    life = r["survival"]
    lines.extend(["", "## 生存事件与右删失", "",
                  "旧 Notebook 把末次活跃日用作事件或删失日，但此时尚未观察到连续失活。此次从首次观察到的活动日起计时，以第一次完整连续 15 个自然日无活动为事件。阈值当天有活动则重置计时。观察到 11 月 14 日，避开质量复核窗口。到观察终点仍未达到阈值者在终点右删失，后来回访的用户也可有首次失活事件。",
                  "", f"共 {life['users']:,} 人，观察到事件 {life['events']:,} 人，右删失 {life['censored']:,} 人。该指标描述首次长间隔，与分类标签的固定未来窗口分别统计。旧版 Cox 系数和 KM 图仅作历史对照。",
                  "", "## 召回名单", "", "按五折为每位用户生成一次折外校准分数，按特征期消费额 × 风险取前 200，同分按用户 ID 排序。名单是历史回测演示，独立测试指标仅来自预先固定的测试折。",
                  "", "[召回名单](../sql_outputs/churn_high_risk_users.csv)"])
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=Path, default=ROOT / "data/sample/user_behavior_sample.csv")
    parser.add_argument("--results-dir", type=Path, default=ROOT / "reports/sql_outputs")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "reports/evaluation")
    args = parser.parse_args()
    manifest_path = args.results_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    sample_hash = sha256(args.sample)
    if manifest.get("status") != "snapshot" or manifest["source"].get("sha256") != sample_hash:
        raise ValueError("Churn requires the same verified raw sample as the published SQL snapshot.")
    events, _ = clean_sample(args.sample)
    x, y = cohort(events)
    life = survival_intervals(events)
    scores, held_out, report = score_users(x, y)
    report["top_k"], report["scenarios"] = decision_metrics(held_out)
    report.update({"run_id": manifest["run_id"], "sample_sha256": sample_hash, "clean_rows": len(events),
                   "survival": {"users": len(life), "events": int(life.event.sum()), "censored": int((~life.event).sum())}})
    priority = x[["monetary", "orders", "recency_days", "has_purchase"]].copy()
    priority.insert(0, "churn_proba", scores)
    priority["value_x_risk"] = scores * priority.monetary
    selected = priority.sort_values("value_x_risk", ascending=False, kind="stable").head(200)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.results_dir) as temp:
        staged = Path(temp) / LIST_NAME
        selected.to_csv(staged, float_format="%.10g")
        with publish_lock(args.results_dir):
            current = json.loads(manifest_path.read_text(encoding="utf-8"))
            if current["run_id"] != manifest["run_id"]:
                raise RuntimeError("SQL snapshot changed during training. Retry against the new snapshot.")
            metadata = file_metadata(staged, status="snapshot", generated_at=utc_now(),
                                     metric_version="churn-oof-platt-v1", sources=[sample_hash])
            current["files"][LIST_NAME] = metadata
            target = args.results_dir / LIST_NAME
            backup = Path(temp) / "previous.csv"
            if target.exists():
                shutil.copy2(target, backup)
            os.replace(staged, target)
            try:
                write_json(manifest_path, current)
            except Exception:
                if backup.exists():
                    os.replace(backup, target)
                else:
                    target.unlink()
                raise
            write_json(args.out_dir / "churn_evaluation.json", report)
            (args.out_dir / "churn_evaluation.md").write_text(report_md(report), encoding="utf-8")
    print(f"Churn: {len(x)} users, holdout AUC {report['roc_auc']:.4f}, {len(selected)} priority users")


if __name__ == "__main__":
    main()
