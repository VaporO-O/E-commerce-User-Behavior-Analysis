import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.rebuild_analysis import identifier, statements
from scripts.snapshot import export_snapshot, inventory_legacy


class Cursor:
    description = [("value",)]

    def __init__(self, fail=False):
        self.fail = fail

    def execute(self, sql):
        if self.fail and "second" in sql:
            raise RuntimeError("source table unavailable")

    def fetchall(self):
        return [(2,)]


class SnapshotPipelineTests(unittest.TestCase):
    def test_partial_export_failure_keeps_previous_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "results"
            out.mkdir()
            (out / "first.csv").write_text("value\n1\n", encoding="utf-8")
            inventory_legacy(out)
            before = {p.name: p.read_bytes() for p in out.iterdir()}
            with patch("scripts.snapshot.RESULT_TABLES", ["first", "second"]):
                with self.assertRaises(RuntimeError):
                    export_snapshot(Cursor(fail=True), out, source={"kind": "mysql"}, validation={"passed": True})
            self.assertEqual(before, {p.name: p.read_bytes() for p in out.iterdir()})

    def test_fixture_identity_is_published_with_every_file(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "results"
            with patch("scripts.snapshot.RESULT_TABLES", ["first"]):
                result = export_snapshot(Cursor(), out, source={"kind": "synthetic_fixture", "synthetic": True}, validation={"passed": True})
            saved = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(result, saved)
            self.assertFalse(saved["data_recomputed"])
            self.assertEqual(saved["status"], "synthetic_fixture")
            self.assertEqual(saved["files"]["first.csv"]["status"], "synthetic_fixture")

    def test_export_alone_is_not_verified_recomputation(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch("scripts.snapshot.RESULT_TABLES", ["first"]):
                result = export_snapshot(Cursor(), Path(directory) / "results", source={"kind": "mysql_export"})
            self.assertEqual(result["status"], "legacy_snapshot")
            self.assertFalse(result["data_recomputed"])

    def test_sql_split_preserves_quoted_delimiters(self):
        query = "-- first\nSELECT 'a;b', 'c--d'; /* comment; */ SELECT 2;"
        self.assertEqual(list(statements(query)), ["SELECT 'a;b', 'c--d'", "SELECT 2"])

    def test_database_names_are_identifiers_not_sql(self):
        self.assertEqual(identifier("ecommerce_2026"), "`ecommerce_2026`")
        with self.assertRaises(ValueError):
            identifier("a; DROP DATABASE b")


if __name__ == "__main__":
    unittest.main()
