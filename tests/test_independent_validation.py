import csv
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import pandas as pd

from scripts.validate_snapshot import clean_sample, ordered_funnel, rounded


class IndependentValidationTests(unittest.TestCase):
    def test_later_valid_path_and_equal_timestamps_advance_the_funnel(self):
        events = pd.DataFrame([
            (1, "2019-10-01 09:00:00", "cart"),
            (1, "2019-10-01 10:00:00", "view"),
            (1, "2019-10-01 11:00:00", "cart"),
            (1, "2019-10-01 12:00:00", "purchase"),
            (2, "2019-10-01 10:00:00", "purchase"),
            (2, "2019-10-01 10:00:00", "cart"),
            (2, "2019-10-01 10:00:00", "view"),
            (3, "2019-10-01 09:00:00", "purchase"),
            (3, "2019-10-01 10:00:00", "view"),
            (3, "2019-10-01 11:00:00", "cart"),
        ], columns=["user_id", "event_time", "event_type"])
        self.assertEqual(ordered_funnel(events, "user_id"), [3, 3, 2])

    def test_missing_sessions_cannot_create_a_cross_user_funnel(self):
        events = pd.DataFrame([
            ("unknown", "2019-10-01 09:00:00", "view"),
            ("unknown", "2019-10-01 10:00:00", "cart"),
            ("unknown", "2019-10-01 11:00:00", "purchase"),
            ("session-1", "2019-10-01 09:00:00", "view"),
        ], columns=["user_session", "event_time", "event_type"])
        self.assertEqual(ordered_funnel(events, "user_session"), [1, 0, 0])

    def test_cleaning_discards_duplicates_invalid_prices_and_outside_dates(self):
        headers = ["event_time", "event_type", "product_id", "category_id",
                   "category_code", "brand", "price", "user_id", "user_session"]
        base = ["2019-10-01 00:00:00 UTC", "purchase", "1", "2", "", "", "1.23", "3", ""]
        outside, free = base.copy(), base.copy()
        outside[0], free[6] = "2019-12-01 00:00:00 UTC", "0"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.csv"
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(headers)
                writer.writerows([base, base, outside, free])
            cleaned, count = clean_sample(path)
        self.assertEqual(count, 4)
        self.assertEqual(len(cleaned), 1)
        self.assertEqual(cleaned.iloc[0]["price"], 123)
        self.assertEqual(cleaned.iloc[0]["user_session"], "unknown")
        self.assertEqual(rounded(1, 8), Decimal("0.13"))
        self.assertIsNone(rounded(1, 0))


if __name__ == "__main__":
    unittest.main()
