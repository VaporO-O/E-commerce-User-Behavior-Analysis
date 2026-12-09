import unittest

import pandas as pd

from scripts.analyze_churn import decision_metrics, survival_intervals


class ChurnEvaluationTests(unittest.TestCase):
    def test_first_completed_spell_and_administrative_censoring(self):
        events = pd.DataFrame({"user_id": [1, 1, 2, 2, 3],
                               "dt": pd.to_datetime(["2019-10-01", "2019-10-16", "2019-10-01",
                                                     "2019-10-17", "2019-10-19"])})
        result = survival_intervals(events, end=pd.Timestamp("2019-10-20"))
        # Activity on day 15 resets the clock; returning on day 16 does not.
        self.assertEqual(result.event.tolist(), [False, True, False])
        self.assertEqual(result.days.tolist(), [19, 15, 1])

    def test_cost_is_charged_for_every_contact(self):
        holdout = pd.DataFrame({"churn": [1, 0, 1, 0], "risk": [.9, .8, .7, .6],
                                "monetary": [0, 10, 20, 30]})
        top, scenarios = decision_metrics(holdout)
        self.assertEqual(top[0]["hits"], 2)
        self.assertEqual(top[0]["precision"], .5)
        self.assertAlmostEqual(scenarios[0]["net"], 2 * .02 * 40 - 4 * 2)
        self.assertAlmostEqual(scenarios[0]["break_even"], .1)
