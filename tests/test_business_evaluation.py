import unittest
from unittest.mock import patch

from agent.app import deterministic_answer
from evals.business import evaluate_case, load_cases, numeric_check


class BusinessEvaluationTests(unittest.TestCase):
    def test_frequency_unit_is_not_purchase_events(self):
        case = load_cases()[2]
        response = deterministic_answer(case["question"])
        response["answer"] = "频次为每位买家的购买事件数，约等于平均订单数。"
        self.assertEqual(evaluate_case(case, response)["status"], "fail")
        response["answer"] = "购买频次为去重购买会话数除以购买用户数。"
        self.assertEqual(evaluate_case(case, response)["status"], "pass")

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

    def test_correct_tool_cannot_hide_a_wrong_or_incomplete_answer(self):
        case = load_cases()[0]
        response = deterministic_answer(case["question"])
        for answer in ("全期 GMV 是 123 元，购买用户 1 人，客单价 123 元，ARPPU 为 123 元。",
                       "GMV 5,172,468.08，购买用户 7,096，客单价 357.19。",
                       "GMV 5,172,468.08，购买用户 7,096，客单价 728.93，ARPPU 357.19。"):
            with self.subTest(answer=answer):
                result = evaluate_case(case, response | {"answer": answer})
                self.assertEqual(result["status"], "fail")

    def test_model_fallback_is_not_a_model_pass(self):
        for case in load_cases():
            response = deterministic_answer(case["question"]) | {"fallback_reason": "llm_error"}
            self.assertEqual(evaluate_case(case, response, mode="llm")["status"], "fail")

    def test_markdown_kpis_preserve_label_value_pairs(self):
        case = load_cases()[0]
        response = deterministic_answer(case["question"])
        answer = ("| 指标 | 数值 |\n| --- | --- |\n| GMV | 5,172,468.08 |\n"
                  "| 购买用户 | 7,096 人 |\n| 客单价 | 357.19 |\n| ARPPU | 728.93 |")
        self.assertEqual(evaluate_case(case, response | {"answer": answer})["status"], "pass")
        for wrong in (answer.replace("357.19", "728.93"), answer.replace("7,096 人", "")):
            self.assertEqual(evaluate_case(case, response | {"answer": wrong})["status"], "fail")

    def test_causal_constraint_allows_plain_language(self):
        case = load_cases()[16]
        response = deterministic_answer(case["question"])
        correct = "名单不能证明召回会提高收入，需要开展对照实验。"
        incorrect = "无需对照实验，名单已经证明召回一定能提升收入。"
        self.assertEqual(evaluate_case(case, response | {"answer": correct})["status"], "pass")
        self.assertEqual(evaluate_case(case, response | {"answer": incorrect})["status"], "fail")

    def test_caution_cannot_cover_up_false_daily_amount(self):
        case = load_cases()[7]
        response = deterministic_answer(case["question"])
        response["answer"] = "当日 GMV 为 123 元，活动归因待复核。"
        self.assertEqual(evaluate_case(case, response)["status"], "fail")

    def test_contradictory_claims_cannot_pass_with_keywords(self):
        for index, answer in [(6, "严格漏斗和无序总览可以混用分母，但不能混用。"),
                              (8, "当天不在数据范围内，归因待复核。"),
                              (11, "零成交：无。待复核。")]:
            case = load_cases()[index]
            response = deterministic_answer(case["question"]) | {"answer": answer}
            self.assertEqual(evaluate_case(case, response)["status"], "fail")


if __name__ == "__main__":
    unittest.main()
