"""Small synthetic CSV fixtures for branches unavailable in legacy snapshots.

These fixtures validate software behavior, not the project's business numbers.
They are intentionally excluded from the numeric business-evaluation score.
"""
import csv
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent.app import get_data_quality, get_kpis


class StructuredDataTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.manifest = {"generated_at": "2026-12-06T00:00:00Z", "metric_version": "test-fixture",
                         "status": "snapshot", "data_recomputed": True,
                         "date_range": {"start": "2019-11-15", "end": "2019-11-16"}, "files": {}}
        self.write_csv("analysis_metrics_overview.csv", [
            {"gmv": 90, "paying_users": 2, "orders": 3, "aov": 30, "arppu": 45, "repurchase_rate": 0.5}
        ])
        self.write_csv("analysis_metrics_daily.csv", [
            {"dt": "2019-11-15", "gmv": 100, "events": 3, "purchase_users": 2, "orders": 2, "aov": 50, "arppu": 50},
            {"dt": "2019-11-16", "gmv": 200, "events": 6, "purchase_users": 2, "orders": 4, "aov": 50, "arppu": 100},
        ])
        self.write_csv("analysis_data_quality_daily.csv", [
            {"dt": "2019-11-15", "gmv": 0, "events": 10, "purchase_users": 0, "quality_status": "purchase_events_missing_suspected", "review_window": "polluted_window_manual_review"},
            {"dt": "2019-11-16", "gmv": 200, "events": 6, "purchase_users": 2, "quality_status": "normal", "review_window": "not_flagged"},
        ])
        patcher = patch("agent.app.RESULTS", self.directory)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_csv(self, name, rows):
        path = self.directory / name
        with path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        self.manifest["files"][name] = {"status": "snapshot", "generated_at": self.manifest["generated_at"],
                                        "metric_version": "test-fixture", "row_count": len(rows),
                                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        (self.directory / "manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def test_overview_reads_structured_values_and_computes_frequency(self):
        result = get_kpis()
        self.assertEqual(result["gmv"], 90)
        self.assertEqual(result["paying_users"], 2)
        self.assertEqual(result["avg_frequency"], 1.5)
        self.assertEqual(result["status"], "snapshot")
        self.assertEqual(result["snapshot"]["metric_version"], "test-fixture")

    def test_single_day_never_uses_overview_or_other_day(self):
        result = get_kpis(date="2019-11-16")
        self.assertEqual(result["gmv"], 200)
        self.assertEqual(result["arppu"], 100)
        self.assertEqual(result["paying_users"], 2)
        self.assertEqual([row["dt"] for row in result["daily"]], ["2019-11-16"])

    def test_range_sums_revenue_but_not_distinct_buyers_or_orders(self):
        result = get_kpis(start_date="2019-11-15", end_date="2019-11-16")
        self.assertEqual(result["gmv"], 300)
        self.assertEqual(result["events"], 9)
        for field in ("paying_users", "orders", "aov", "arppu", "avg_frequency", "repurchase_rate"):
            self.assertIsNone(result.get(field), field)

    def test_partial_range_does_not_present_partial_gmv_as_total(self):
        result = get_kpis(start_date="2019-11-15", end_date="2019-11-17")
        self.assertIsNone(result["gmv"])
        self.assertEqual(result["covered_gmv"], 300)
        self.assertFalse(result["coverage"]["complete"])
        self.assertEqual(result["coverage"]["missing_dates"], ["2019-11-17"])

    def test_quality_assessment_uses_requested_date(self):
        missing = get_data_quality(date="2019-11-15")
        normal = get_data_quality(date="2019-11-16")
        self.assertEqual(missing["assessment"], "manual_review")
        self.assertEqual(normal["assessment"], "normal")
        self.assertEqual([row["dt"] for row in normal["daily_snapshot"]], ["2019-11-16"])
        self.assertIn("不等于", normal["conclusion"])

    def test_normal_observed_day_does_not_clear_missing_quality_date(self):
        result = get_data_quality(start_date="2019-11-16", end_date="2019-11-17")
        self.assertEqual(result["assessment"], "incomplete")
        self.assertEqual(result["covered_assessment"], "normal")
        self.assertFalse(result["coverage"]["complete"])
        self.assertEqual(result["coverage"]["missing_dates"], ["2019-11-17"])
        self.assertIn("2019-11-17", result["conclusion"])

    def test_flagged_observed_days_preserve_quality_gap_boundary(self):
        result = get_data_quality(start_date="2019-11-15", end_date="2019-11-17")
        self.assertEqual(result["assessment"], "incomplete")
        self.assertEqual(result["covered_assessment"], "manual_review")
        self.assertEqual(result["coverage"]["missing_dates"], ["2019-11-17"])
        self.assertEqual(result["flagged_dates"], ["2019-11-15"])

    def test_unordered_daily_ratio_above_one_is_preserved_and_explained(self):
        self.write_csv("analysis_metrics_daily.csv", [
            {"dt": "2019-11-15", "gmv": 100, "events": 10, "purchase_users": 6, "cart_users": 3,
             "orders": 6, "aov": 16.6667, "arppu": 16.6667, "cart_to_purchase_rate": 2.0}
        ])
        result = get_kpis(date="2019-11-15")
        self.assertEqual(result["cart_to_purchase_rate"], 2.0)
        self.assertRegex(result["rate_interpretation"], "无序|独立行为")
        warnings = result["rate_warnings"]
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]["metric"], "cart_to_purchase_rate")
        self.assertEqual(warnings[0]["value"], 2.0)
        self.assertIn("严格", warnings[0]["explanation"])

    def test_changed_csv_is_rejected_until_manifest_is_refreshed(self):
        path = self.directory / "analysis_metrics_overview.csv"
        path.write_bytes(path.read_bytes().replace(b"90,", b"99,"))
        result = get_kpis()
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["gmv"])
        self.assertEqual(result["evidence"], [])

    def test_explicit_synthetic_fixture_cannot_be_business_evidence(self):
        self.manifest["status"] = "synthetic_fixture"
        self.manifest["fixture_validation_only"] = True
        self.manifest["files"]["analysis_metrics_overview.csv"]["status"] = "synthetic_fixture"
        (self.directory / "manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        result = get_kpis()
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["gmv"])
        self.assertEqual(result["evidence"], [])


if __name__ == "__main__":
    unittest.main()
