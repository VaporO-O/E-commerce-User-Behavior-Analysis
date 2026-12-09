import unittest
from unittest.mock import patch

from agent.app import deterministic_answer
from evals.business import evaluate_case, load_cases, numeric_check


class BusinessEvaluationTests(unittest.TestCase):
    def test_fixed_business_questions(self):
        cases = load_cases()
        self.assertEqual(len(cases), 20)
        self.assertEqual(len({case["id"] for case in cases}), 20)
        for case in cases:
            with self.subTest(question=case["id"]):
                evaluated = evaluate_case(case, deterministic_answer(case["question"]))
                failures = [item for item in evaluated["checks"] if item["status"] == "fail"]
                self.assertEqual(failures, [])

    @patch("evals.business.csv_rows")
    def test_numeric_evaluator_rejects_wrong_source_value(self, rows):
        rows.return_value = [{"gmv": "100", "aov": "50", "arppu": "100", "paying_users": "1", "repurchase_rate": "1"}]
        result = {"gmv": 101, "aov": 50, "arppu": 100, "paying_users": 1, "repurchase_rate": 1}
        self.assertEqual(numeric_check("kpi_data", result, {})["status"], "fail")

    @patch("evals.business.csv_rows", return_value=[])
    def test_missing_data_never_earns_numeric_credit(self, rows):
        result = numeric_check("kpi_data", {"status": "unavailable", "gmv": None}, {})
        self.assertEqual(result["status"], "skip")


if __name__ == "__main__":
    unittest.main()
