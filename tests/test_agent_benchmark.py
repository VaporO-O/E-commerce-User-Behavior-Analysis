"""Regression tests for the frozen question bank, controls and model plan guard."""

import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from agent import app, dynamic
from agent.api import create_app
from evals import runner
from evals.benchmark import dataset, publish, scoring
from evals.benchmark.execute import snapshot
from evals.benchmark.truth import ROOT, aggregate

ARCHIVE = ROOT / "reports/evaluation/benchmark"


def read(filename):
    return json.loads((ARCHIVE / filename).read_text(encoding="utf8"))


class BenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bank, cls.digest = dataset.load()
        cls.cases = {c["id"]: c for c in cls.bank}
        cls.replays = [
            json.loads(line)
            for line in (ARCHIVE / "model-replay.jsonl").read_text(encoding="utf8").splitlines()
        ]

    def test_frozen_inputs(self):
        self.assertEqual(self.digest, read("before.json")["dataset"])
        self.assertEqual(sum(len(c["turns"]) for c in self.bank), 260)
        self.assertEqual(len(self.cases), 200)
        for r in self.replays:
            self.assertEqual(r["dataset"], self.digest)
            case = self.cases[r["case"]]
            self.assertEqual((case["split"], case["origin"], case["source"]), ("dev", "codex", "orders"))

    def test_family_leakage_and_duplicate_rejected(self):
        for key, pattern in [("family", "问题族跨集合"), ("turns", "题面重复")]:
            changed = copy.deepcopy(self.bank)
            src = next(c for c in changed if c["split"] == "dev" and c["suite"] == "business")
            dst = next(c for c in changed if c["split"] == "test" and c["suite"] == "business")
            dst[key] = src[key]
            with self.assertRaisesRegex(ValueError, pattern):
                dataset.validate(changed)

    def test_reference_join_and_filter(self):
        rows = aggregate("staff", {"agg": "sum", "key": "工时", "by": "city"})
        self.assertEqual(rows, [{"dimension": "上海", "result": 524}, {"dimension": "成都", "result": 208}])
        turn = self.cases["S023"]["turns"][0]
        self.assertEqual(turn["truth"]["rows"][0], {"dimension": "北京", "result": 830})
        self.assertIn({"dimension": "合肥", "result": 360}, turn["truth"]["rows"])

    def test_numeric_format_and_null(self):
        self.assertTrue(scoring.displayed("变化额 +77,302.40", 77302.4))
        self.assertFalse(scoring.displayed("变化率 -8.50%", 8.5, True))
        self.assertFalse(scoring.displayed("日期 2019-10-01", 10))
        self.assertFalse(scoring.displayed("9.10%", 9.1))
        turn = self.cases["M015"]["turns"][1]
        payload = {
            "answer": "客单价 不可用",
            "query": {"date": "2019-11-15"},
            "evidence": ["fixture"],
            "results": [{"result": {"status": "snapshot", "aov": None}}],
            "tool_trace": ["get_kpis"],
        }
        self.assertEqual(scoring.score(turn, payload), [])
        self.assertIn("boundary", scoring.score(turn, payload | {"answer": "客单价 0"}))

    def test_paid_plan_replay_before_and_after_guard(self):
        failures, rejected = [], []
        tables = snapshot("orders")["tables"]
        for row in self.replays:
            case = self.cases[row["case"]]
            if runner.evaluate(case, replay=row)["status"] == "fail":
                failures.append(row["case"])
            args = row["result"]["results"][0]["arguments"]
            call = {"function": {"name": "aggregate", "arguments": json.dumps(args)}}
            reply = {"choices": [{"message": {"tool_calls": [call]}}]}
            with (
                patch.dict(os.environ, AGENT_LLM_URL="mock"),
                patch.object(app, "model_configured", return_value=True),
                patch.object(app, "call_llm", return_value=reply),
            ):
                try:
                    dynamic.model_plans(case["turns"][0]["question"], tables)
                except dynamic.InvalidPlan:
                    rejected.append(row["case"])
        self.assertEqual(failures, ["S023"])
        self.assertEqual(rejected, failures)

    def test_ambiguous_filter_fails_closed(self):
        tables = [{"columns": [{"name": "revenue"}, {"name": "amount"}]}]
        with self.assertRaisesRegex(dynamic.SourceError, "筛选字段不唯一"):
            dynamic.split_filter("金额大于20的销量", tables)
        _, filters = dynamic.split_filter("amount大于20的销量", tables)
        self.assertEqual(filters[0].column, "amount")

    def test_model_only_sentence_rejects_filter_as_measure(self):
        tables = snapshot("orders")["tables"]
        question = "针对利润大于10的记录，请按地区统计销售额的平均值"
        self.assertIsNone(dynamic.local_plan(question, tables, None))
        plan = dynamic.Plan(
            table="orders",
            metric="profit",
            aggregate="avg",
            group_by="region",
            filters=[dynamic.Filter(column="profit", op=">", value=10)],
        )
        with self.assertRaises(dynamic.InvalidPlan):
            dynamic.check_filter_metric(question, tables, plan)
        dynamic.check_filter_metric(question, tables, plan.model_copy(update={"metric": "amount"}))

    def test_filter_and_metric_can_match(self):
        tables = snapshot("orders")["tables"]
        question = "按城市统计利润不低于0的利润"
        local = dynamic.local_plan(question, tables, None)
        self.assertEqual(local.metric, "profit")
        dynamic.check_filter_metric(question, tables, local)

    def test_controls_are_isolated(self):
        cases = [self.cases["S013"]]
        aliases = dynamic.ALIASES.copy()
        self.assertEqual(runner.run(cases, "no_alias")[0]["status"], "fail")
        self.assertEqual(dynamic.ALIASES, aliases)
        self.assertEqual(runner.run(cases)[0]["status"], "pass")
        with self.assertRaises(ValueError):
            runner.experiments([c for c in self.bank if c["split"] == "test"], "memory")

    def test_compare_and_regression_gate(self):
        current = [c for c in self.bank if c["split"] != "test"]
        previous = read("after.json")
        previous["cases"] = [c for c in previous["cases"] if c["split"] != "test"]
        latest = {"dataset": self.digest, "cases": runner.run(current)}
        self.assertEqual(runner.compare(previous, latest)["regressed"], [])
        for broken in (
            latest | {"dataset": "wrong"},
            latest | {"cases": []},
            latest | {"cases": latest["cases"] * 2},
        ):
            with self.assertRaises(ValueError):
                runner.compare(previous, broken)

    def test_static_archive(self):
        expected = publish.build(ARCHIVE)
        self.assertEqual(expected, read("summary.json"))
        with (
            tempfile.TemporaryDirectory() as folder,
            TestClient(create_app(Path(folder) / "tmp.db", app.deterministic_answer)) as client,
            patch.object(app, "call_llm") as model,
        ):
            response = client.get("/api/evaluations/benchmark")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), expected)
            model.assert_not_called()
