#!/usr/bin/env python
"""Reproduce fixed business checks and separately labelled mocked protocol tests.

Default: python scripts/evaluate_agent.py
Real provider (explicit opt-in): python scripts/evaluate_agent.py --mode llm
The default does not contact an external model even if API variables are set.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import unittest
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent.app import deterministic_answer, llm_answer
from evals.business import data_provenance, evaluate_case, load_cases, summarize


def run_protocol_tests():
    stream = io.StringIO()
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern="test_llm_protocol.py")
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    return {"kind": "mock_protocol_only", "tests_run": result.testsRun,
            "passed": result.testsRun - len(result.failures) - len(result.errors) - len(result.skipped),
            "failures": len(result.failures), "errors": len(result.errors), "skipped": len(result.skipped),
            "details": stream.getvalue(), "limitation": "模型返回由 mock 提供；仅验证协议处理，不能作为真实模型效果分数。"}


def markdown(report):
    summary = report["business"]["summary"]
    protocol = report["mock_protocol"]
    lines = ["# Agent 业务回归评测", "", f"生成时间（UTC）：{report['generated_at']}", "",
             f"运行模式：**{report['business']['mode']}**；固定业务题 **{summary['passed']}/{summary['cases']}** 通过。", "",
             "数字一致性只比较工具返回的结构化数值与本地 CSV。缺少源数据的检查记为跳过，不计入分母；这不是对原始事件重算正确性的证明，也不是对自由文本所有陈述的自动事实核验。", "",
             "| 检查类别 | 通过 | 失败 | 跳过 | 已测通过率 |", "| --- | ---: | ---: | ---: | ---: |"]
    labels = {"routing": "预期工具路由", "numeric_consistency": "结构化数字与 CSV 一致性", "evidence": "证据路径与数据源完整性",
              "date_parsing": "日期解析", "data_freshness": "数据新鲜度标识", "definition_boundaries": "指标口径边界",
              "attribution_boundaries": "拒绝过度归因", "availability": "数据不可用时的边界"}
    for name, score in summary["categories"].items():
        rate = f"{score['score']:.1%}" if score["score"] is not None else "未测"
        lines.append(f"| {labels.get(name, name)} | {score['pass']} | {score['fail']} | {score['skip']} | {rate} |")
    lines += ["", f"数据清单状态：`{report['data']['manifest_status']}`；`data_recomputed={str(report['data']['data_recomputed']).lower()}`。", "",
              "## 模型与协议验证分开记录", "",
              f"- Mock 协议测试：{protocol['passed']}/{protocol['tests_run']}，失败 {protocol['failures']}，错误 {protocol['errors']}。模型输出由测试构造，只验证有证据才回答、参数校验、二轮工具结果回传和异常回退。",
              f"- 真实模型评测：**{report['real_model']['status']}**。{report['real_model']['detail']}", "",
              "## 逐题结果", "", "| 编号 | 问题 | 结果 | 跳过的数值检查 |", "| --- | --- | --- | --- |"]
    for case in report["business"]["cases"]:
        skipped = [c["detail"] for c in case["checks"] if c["status"] == "skip" and c["category"] == "numeric_consistency"]
        lines.append(f"| {case['id']} | {case['question']} | {case['status']} | {'；'.join(skipped) or '无'} |")
    failed = [(case["id"], c) for case in report["business"]["cases"] for c in case["checks"] if c["status"] == "fail"]
    if failed:
        lines += ["", "## 待修复", ""]
        lines += [f"- {qid} / {item['category']}：{item['detail']}" for qid, item in failed]
    lines += ["", "## 复现与范围", "", "```powershell", "python -m unittest discover -s tests -v", "python scripts/evaluate_agent.py", "```", "",
              "20 题来自当前项目的固定业务场景。口径与归因检查采用关键词/结构化规则，属于回归测试，不能代替人工审阅或开放问题泛化评测。报告 JSON 保留逐题完整回答、工具结果、评分理由和源文件 SHA-256。", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("deterministic", "llm"), default="deterministic")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "reports" / "evaluation")
    args = parser.parse_args()
    if args.mode == "llm" and not (os.environ.get("AGENT_LLM_URL") and os.environ.get("AGENT_API_KEY")):
        parser.error("真实模型评测需要显式配置 AGENT_LLM_URL 和 AGENT_API_KEY；默认规则评测不需要。")
    answer_fn = deterministic_answer if args.mode == "deterministic" else llm_answer
    cases = [evaluate_case(case, answer_fn(case["question"])) for case in load_cases()]
    modes = dict(Counter(case["response"]["mode"] for case in cases))
    report = {"generated_at": datetime.now(timezone.utc).isoformat(), "data": data_provenance(),
              "business": {"mode": args.mode, "response_modes": modes, "summary": summarize(cases), "cases": cases},
              "mock_protocol": run_protocol_tests(),
              "real_model": {"status": "未运行" if args.mode == "deterministic" else "已运行",
                             "detail": "此次只运行确定性规则与 mock 协议测试，没有调用真实模型。" if args.mode == "deterministic" else f"模型 {os.environ.get('AGENT_MODEL', 'default')}；响应模式 {modes}。降级规则回答单列，不应作为模型成功回答。"}}
    args.out_dir.mkdir(parents=True, exist_ok=True)
    stem = "agent_business_eval" if args.mode == "deterministic" else "agent_real_model_eval"
    (args.out_dir / f"{stem}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (args.out_dir / f"{stem}.md").write_text(markdown(report), encoding="utf-8")
    summary = report["business"]["summary"]
    protocol = report["mock_protocol"]
    print(f"Business ({args.mode}): {summary['passed']}/{summary['cases']} passed")
    print(f"Mock protocol: {protocol['passed']}/{protocol['tests_run']} passed; real model: {report['real_model']['status']}")
    print(args.out_dir / f"{stem}.md")
    return int(bool(summary["failed"] or protocol["failures"] or protocol["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
