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
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent.app import deterministic_answer, llm_answer, model_configured
from agent.config import load_provider
from evals.business import data_provenance, evaluate_case, evaluate_sql, load_cases, sample_digest, sql_cases, summarize


def run_protocol_tests():
    stream = io.StringIO()
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern="test_llm_protocol.py")
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    return {"kind": "mock_protocol_only", "tests_run": result.testsRun,
            "passed": result.testsRun - len(result.failures) - len(result.errors) - len(result.skipped),
            "failures": len(result.failures), "errors": len(result.errors), "skipped": len(result.skipped),
            "details": stream.getvalue(), "limitation": "模型返回由 mock 提供；仅验证协议处理，不能作为真实模型效果分数。"}


def model_timings(cases):
    """Logged provider wait time per question, including unsuccessful attempts."""
    return [sum(step.get("ms", 0) for step in case["response"].get("workflow", [])
                if step["node"] in {"plan", "review"}) / 1000 for case in cases]


def markdown(report):
    summary = report["business"]["summary"]
    protocol = report["mock_protocol"]
    lines = ["# Agent " + ("Text-to-SQL 评测" if report["suite"] == "sql" else "业务回归评测"), "", f"生成时间（UTC）：{report['generated_at']}", "",
             f"运行模式：**{report['business']['mode']}**；固定业务题 **{summary['passed']}/{summary['cases']}** 通过。", "",
             "独立核对工具数值和指定题目的最终回答字段。模型模式下，回退题计为模型失败。缺少源数据的数值检查标为跳过。", "",
             f"规则回退 {report['business']['fallback_count']} 题，回退原因 {report['business']['fallback_reasons']}。", "",
             f"模型接口累计报告 {report['business']['tokens']} tokens。各轮节点耗时记录在 JSON 中。", "",
             "| 检查类别 | 通过 | 失败 | 跳过 | 已测通过率 |", "| --- | ---: | ---: | ---: | ---: |"]
    labels = {"routing": "预期工具路由", "numeric_consistency": "结构化数字与 CSV 一致性", "evidence": "证据路径与数据源完整性",
              "date_parsing": "日期解析", "data_freshness": "数据新鲜度标识", "definition_boundaries": "指标口径边界",
              "attribution_boundaries": "拒绝过度归因", "availability": "数据不可用时的边界",
              "model_completion": "模型路径未回退", "answer_present": "回答非空", "answer_values": "最终回答字段",
              "answer_scope": "回答中的时间范围"}
    for name, score in summary["categories"].items():
        rate = f"{score['score']:.1%}" if score["score"] is not None else "未测"
        lines.append(f"| {labels.get(name, name)} | {score['pass']} | {score['fail']} | {score['skip']} | {rate} |")
    lines += ["", f"数据清单状态：`{report['data']['manifest_status']}`；`data_recomputed={str(report['data']['data_recomputed']).lower()}`。", "",
              "## 模型与协议验证分开记录", "",
              f"- Mock 协议测试：{protocol['passed']}/{protocol['tests_run']}，失败 {protocol['failures']}，错误 {protocol['errors']}。模型输出由测试构造，只验证有证据才回答、参数校验、二轮工具结果回传和异常回退。",
              f"- 真实模型评测：**{report['real_model']['status']}**。{report['real_model']['detail']}", "",
              "## 逐题结果", ""]
    cases = report["business"]["cases"]
    live = report["business"]["mode"] == "llm"
    workers = report["business"].get("workers", 1)
    times = model_timings(cases)
    timed = live and any(times)
    if report["business"].get("answer_sources", {}).get("tool_report"):
        counts = report["business"]["answer_sources"]
        lines += [f"模型选择工具并由本地生成报告 {counts['tool_report']} 题，模型撰写回答 {counts.get('model_text', 0)} 题。"
                  "通过率反映问答系统的表现，不能直接视为模型自由生成的准确率。", ""]
    if cases and all("elapsed_ms" in case["response"] for case in cases):
        elapsed_times = [c["response"]["elapsed_ms"] / 1000 for c in cases]
        lines += [f"从收到问题到返回答案的中位耗时为 {median(elapsed_times):.1f} 秒，最长 {max(elapsed_times):.1f} 秒。"
                  "不含评测打分和网页传输。", ""]
    if timed:
        lines += [
            f"每题累计等待模型响应的中位数为 {median(times):.1f} 秒，最长 {max(times):.1f} 秒。只统计模型请求耗时。"
            "用量仅包含接口已返回的 token 统计，超时请求可能没有用量记录。", "",
            "| 编号 | 问题 | 结果 | 实际路径或回退原因 | 跳过的数值检查 | 模型耗时 | Tokens |",
            "| --- | --- | --- | --- | --- | ---: | ---: |"]
    else:
        lines += ["| 编号 | 问题 | 结果 | 实际路径或回退原因 | 跳过的数值检查 |", "| --- | --- | --- | --- | --- |"]
    for case, elapsed in zip(cases, times):
        skipped = [c["detail"] for c in case["checks"] if c["status"] == "skip" and c["category"] == "numeric_consistency"]
        path = case["response"].get("fallback_reason") or case["response"].get("answer_source", case["response"]["mode"])
        suffix = f" {elapsed:.1f}s | {case['response'].get('tokens', 0)} |" if timed else ""
        lines.append(f"| {case['id']} | {case['question']} | {case['status']} | {path} | {'；'.join(skipped) or '无'} |" + suffix)
    failed = [(case["id"], c) for case in cases for c in case["checks"] if c["status"] == "fail"]
    if failed:
        lines += ["", "## 待修复", ""]
        lines += [f"- {qid} / {item['category']}：{item['detail']}" for qid, item in failed]
    lines += ["", "## 复现与范围", "", "```powershell", "python -m unittest discover -s tests -v",
              f"python scripts/evaluate_agent.py --mode {report['business']['mode']} --suite {report['suite']}"
              + (f" --workers {workers}" if workers > 1 else ""), "```", "",
              "固定问题采用结构化结果和关键字段检查。措辞差异可能导致误判，开放式陈述需要人工复核。报告 JSON 保留回答、工具结果、评分理由和源文件 SHA-256。", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("deterministic", "llm"), default="deterministic")
    parser.add_argument("--suite", choices=("business", "sql"), default="business")
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=1,
                        help="模型评测并发题数，默认串行")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "reports" / "evaluation")
    parser.add_argument("--replay", type=Path, help="使用已保存的同套模型答卷重新评分，无需模型接口")
    args = parser.parse_args()
    replay = {}
    if args.replay:
        saved = json.loads(args.replay.read_text(encoding="utf-8"))
        if (saved["suite"] != args.suite or saved["business"]["mode"] != "llm" or args.mode != "llm"
                or saved["data"] != data_provenance()):
            parser.error("重评要求 --mode llm，且答卷与当前题组、数据快照一致")
        replay = {case["id"]: case for case in saved["business"]["cases"]}
    elif args.mode == "llm":
        load_provider()
    if args.mode == "llm" and not args.replay and not model_configured():
        parser.error("请配置 AGENT_LLM_URL 与 AGENT_API_KEY。本机回环地址可免密钥。")
    answer_fn = deterministic_answer if args.mode == "deterministic" else llm_answer
    questions = sql_cases() if args.suite == "sql" else load_cases()

    def run_case(case):
        case_id, question = case[:2] if args.suite == "sql" else (case["id"], case["question"])
        if args.replay:
            if replay.get(case_id, {}).get("question") != question:
                parser.error(f"{case_id} 缺失或题面已变动，需重新请求模型")
            response = replay[case_id]["response"]
        else:
            started = monotonic()
            response = answer_fn(question)
            if args.mode == "llm":
                response["elapsed_ms"] = round((monotonic() - started) * 1000)
        evaluate = evaluate_sql if args.suite == "sql" else evaluate_case
        evaluated = evaluate(case, response, mode=args.mode)
        for item in response["results"]:
            result = item["result"]
            if "sample" in result:
                result["sample_sha256"] = sample_digest(result.pop("sample"))
        if args.mode == "llm":
            print(evaluated["id"], evaluated["status"], response.get("fallback_reason", response.get("answer_source", response["mode"])),
                  response.get("llm_error", ""), response.get("tokens", 0), "tokens", flush=True)
        return evaluated

    if args.workers == 1 or args.replay or args.mode != "llm":
        cases = [run_case(case) for case in questions]
    else:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(run_case, case): i for i, case in enumerate(questions)}
            completed = {futures[future]: future.result() for future in as_completed(futures)}
            cases = [completed[i] for i in range(len(questions))]
    reasons = Counter(c["response"]["fallback_reason"] for c in cases if c["response"].get("fallback_reason"))
    modes = dict(Counter(case["response"]["mode"] for case in cases))
    sources = Counter(c["response"].get("answer_source", c["response"]["mode"]) for c in cases)
    report = {"generated_at": datetime.now(timezone.utc).isoformat(), "data": data_provenance(), "suite": args.suite,
              "business": {"mode": args.mode, "response_modes": modes, "summary": summarize(cases), "cases": cases,
                           "workers": args.workers if args.mode == "llm" and not args.replay else 1,
                           "answer_sources": dict(sources),
                           "tokens": sum(c["response"].get("tokens", 0) for c in cases),
                           "fallback_count": sum(reasons.values()), "fallback_reasons": dict(reasons)},
              "mock_protocol": run_protocol_tests(),
              "real_model": {"status": "未运行" if args.mode == "deterministic" else "已运行",
                             "detail": "此次只运行确定性规则与 mock 协议测试，没有调用真实模型。" if args.mode == "deterministic" else f"模型 {os.environ.get('AGENT_MODEL', 'default')}；响应模式 {modes}。降级规则回答单列，不应作为模型成功回答。"}}
    if args.replay:
        report["real_model"] = dict(saved["real_model"], status="已用原始模型回答离线重评")
        report["inference_at"] = saved.get("inference_at", saved["generated_at"])
    args.out_dir.mkdir(parents=True, exist_ok=True)
    stem = "agent_business_eval" if args.mode == "deterministic" else "agent_real_model_eval"
    if args.suite == "sql":
        stem = "agent_sql_eval" if args.mode == "deterministic" else "agent_sql_real_model_eval"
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
