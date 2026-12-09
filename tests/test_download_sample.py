"""Offline download/sampling safety checks using synthetic compressed fixtures."""
from __future__ import annotations

import contextlib
import csv
import gzip
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import download_sample as downloader
from scripts import sample_by_user as original


class FakeResponse:
    def __init__(self, body, status=206, headers=None):
        self.body = body
        self.raw = io.BytesIO(body)
        self.status_code = status
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise downloader.requests.HTTPError(str(self.status_code))

    def iter_content(self, chunk_size):
        for i in range(0, len(self.body), 2):
            yield self.body[i:i + 2]


class DownloadRangeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.meta = {"url": "https://example.invalid/month.gz", "size": 10,
                     "etag": '"immutable-fixture"', "last_modified": "Sun, 06 Dec 2026 00:00:00 GMT",
                     "range_supported": True}

    def response(self, body=b"3456", **changes):
        headers = {"Content-Range": "bytes 3-6/10", "Content-Length": "4", "ETag": self.meta["etag"]}
        headers.update(changes.pop("headers", {}))
        return FakeResponse(body, headers=headers, **changes)

    @patch("scripts.download_sample.requests.get")
    def test_valid_range_records_checksum_and_can_resume_without_network(self, request):
        request.return_value = self.response()
        receipt = downloader.download_part(self.meta, self.directory, 3, 6, 0)
        path = self.directory / "000000000003-000000000006.bin"
        self.assertEqual(path.read_bytes(), b"3456")
        self.assertEqual(receipt["sha256"], hashlib.sha256(b"3456").hexdigest())
        request.side_effect = AssertionError("valid completed part should be reused")
        self.assertEqual(downloader.download_part(self.meta, self.directory, 3, 6, 0), receipt)

    @patch("scripts.download_sample.requests.get")
    def test_wrong_content_range_is_never_published(self, request):
        request.return_value = self.response(headers={"Content-Range": "bytes 4-7/10"})
        with self.assertRaises(ValueError):
            downloader.download_part(self.meta, self.directory, 3, 6, 0)
        self.assertEqual(list(self.directory.glob("*.bin")), [])

    @patch("scripts.download_sample.requests.get")
    def test_ignored_range_never_appends_whole_response_as_a_part(self, request):
        request.return_value = self.response(body=b"0123456789", status=200)
        with self.assertRaises(downloader.RangeUnsupported):
            downloader.download_part(self.meta, self.directory, 3, 6, 0)
        self.assertEqual(list(self.directory.glob("*.bin")), [])

    @patch("scripts.download_sample.requests.get")
    def test_truncated_range_keeps_partial_only(self, request):
        request.return_value = self.response(body=b"34")
        with self.assertRaises(ValueError):
            downloader.download_part(self.meta, self.directory, 3, 6, 0)
        self.assertEqual(list(self.directory.glob("*.bin")), [])
        self.assertEqual(list(self.directory.glob("*.json")), [])

    @patch("scripts.download_sample.requests.get")
    def test_changed_remote_version_is_rejected(self, request):
        request.return_value = self.response(headers={"ETag": '"different-version"'})
        with self.assertRaises(ValueError):
            downloader.download_part(self.meta, self.directory, 3, 6, 0)
        self.assertEqual(list(self.directory.glob("*.bin")), [])

    @patch("scripts.download_sample.requests.get")
    def test_corrupted_cached_part_is_redownloaded(self, request):
        request.return_value = self.response()
        downloader.download_part(self.meta, self.directory, 3, 6, 0)
        path = self.directory / "000000000003-000000000006.bin"
        path.write_bytes(b"xxxx")
        request.reset_mock()
        downloader.download_part(self.meta, self.directory, 3, 6, 0)
        self.assertEqual(request.call_count, 1)
        self.assertEqual(path.read_bytes(), b"3456")

    @patch("scripts.download_sample.requests.get")
    @patch("scripts.download_sample.probe")
    def test_month_merge_uses_ordered_nonoverlapping_ranges(self, probe, request):
        payload = b"0123456789"
        probe.return_value = self.meta

        def serve(url, headers, **kwargs):
            start, end = map(int, headers["Range"].removeprefix("bytes=").split("-"))
            return FakeResponse(payload[start:end + 1], headers={
                "Content-Range": f"bytes {start}-{end}/10", "Content-Length": str(end - start + 1), "ETag": self.meta["etag"]})

        request.side_effect = serve
        with patch.object(downloader, "MONTHS", {"fixture": {"url": self.meta["url"], "rows": 1}}), contextlib.redirect_stdout(io.StringIO()):
            receipt = downloader.download_month("fixture", self.directory, workers=3, part_bytes=4, retries=0)
        self.assertEqual((self.directory / "fixture.csv.gz").read_bytes(), payload)
        self.assertEqual(receipt["sha256"], hashlib.sha256(payload).hexdigest())
        self.assertFalse(receipt["gzip_validated"])


class SamplingEquivalenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.raw = self.directory / "raw"
        self.raw.mkdir()
        self.rate, self.seed = 0.5, "fixture-seed"
        yes = next(str(i) for i in range(1, 1000) if original.is_selected_user(str(i), self.rate, self.seed))
        no = next(str(i) for i in range(1, 1000) if not original.is_selected_user(str(i), self.rate, self.seed))
        self.selected_user, self.unselected_user = yes, no
        self.months, self.downloads = {}, []
        for month, dates in (("2019-Oct", ["2019-10-01", "2019-10-12", "2019-10-31"]),
                             ("2019-Nov", ["2019-11-01", "2019-11-17", "2019-11-30"])):
            rows = []
            for index, day in enumerate(dates):
                user = yes if index != 1 else no
                rows.append([day + " 12:00:00 UTC", "view" if index == 0 else "purchase", "1001",
                             "2053013555631882655", "", 'brand, "quoted"', "1.00", user, f"session-{month}-{index}"])
            path = self.raw / f"{month}.csv"
            with path.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(original.EXPECTED_COLUMNS)
                writer.writerows(rows)
            compressed = path.with_suffix(".csv.gz")
            compressed.write_bytes(gzip.compress(path.read_bytes(), mtime=0))
            self.months[month] = {"url": f"https://example.invalid/{month}.csv.gz", "rows": len(rows)}
            self.downloads.append({"file": str(compressed), "url": self.months[month]["url"],
                                   "size": compressed.stat().st_size, "sha256": downloader.digest_file(compressed)})
        self.output = self.directory / "sample.csv"
        self.summary = self.directory / "summary.json"

    def run_sample(self):
        with patch.object(downloader, "MONTHS", self.months), patch.object(downloader, "EXPECTED_TOTAL_ROWS", 6), contextlib.redirect_stdout(io.StringIO()):
            return downloader.sample_months(self.downloads, self.output, self.summary, self.rate, self.seed, chunksize=1)

    def test_chunked_user_sample_matches_original_script_bytes_across_months(self):
        oracle = self.directory / "oracle.csv"
        args = ["sample_by_user.py", "--input-dir", str(self.raw), "--output", str(oracle),
                "--summary", str(self.directory / "oracle.json"), "--rate", str(self.rate), "--seed", self.seed,
                "--progress-every", "0"]
        with patch("sys.argv", args), contextlib.redirect_stdout(io.StringIO()):
            original.main()
        summary = self.run_sample()
        self.assertEqual(self.output.read_bytes(), oracle.read_bytes())
        self.assertEqual(summary["total_rows"], 6)
        self.assertEqual(summary["sampled_rows"], 4)
        self.assertEqual(summary["sampled_users"], 1)
        self.assertEqual([item["sampled_rows"] for item in summary["input_files"]], [2, 2])
        with self.output.open(newline="", encoding="utf-8") as handle:
            selected = list(csv.DictReader(handle))
        self.assertEqual({row["user_id"] for row in selected}, {self.selected_user})
        self.assertEqual({row["event_time"][:7] for row in selected}, {"2019-10", "2019-11"})

    def test_month_count_mismatch_does_not_replace_existing_sample(self):
        self.output.write_bytes(b"existing-valid-sample")
        self.summary.write_bytes(b"existing-valid-summary")
        self.months["2019-Nov"]["rows"] += 1
        with self.assertRaises(ValueError):
            self.run_sample()
        self.assertEqual(self.output.read_bytes(), b"existing-valid-sample")
        self.assertEqual(self.summary.read_bytes(), b"existing-valid-summary")

    def test_truncated_second_month_never_publishes_partial_two_month_sample(self):
        self.output.write_bytes(b"existing-valid-sample")
        self.summary.write_bytes(b"existing-valid-summary")
        path = Path(self.downloads[1]["file"])
        path.write_bytes(path.read_bytes()[:-8])
        with self.assertRaises((EOFError, gzip.BadGzipFile, OSError)):
            self.run_sample()
        self.assertEqual(self.output.read_bytes(), b"existing-valid-sample")
        self.assertEqual(self.summary.read_bytes(), b"existing-valid-summary")

    def test_corrupt_gzip_crc_never_publishes_sample(self):
        self.output.write_bytes(b"existing-valid-sample")
        self.summary.write_bytes(b"existing-valid-summary")
        path = Path(self.downloads[1]["file"])
        payload = bytearray(path.read_bytes())
        payload[-8] ^= 1
        path.write_bytes(payload)
        with self.assertRaises((gzip.BadGzipFile, OSError)):
            self.run_sample()
        self.assertEqual(self.output.read_bytes(), b"existing-valid-sample")
        self.assertEqual(self.summary.read_bytes(), b"existing-valid-summary")

    def test_summary_publish_failure_restores_previous_sample_and_summary(self):
        self.output.write_bytes(b"existing-valid-sample")
        self.summary.write_bytes(b"existing-valid-summary")
        with patch("scripts.download_sample.write_json", side_effect=OSError("fixture disk failure")):
            with self.assertRaises(OSError):
                self.run_sample()
        self.assertEqual(self.output.read_bytes(), b"existing-valid-sample")
        self.assertEqual(self.summary.read_bytes(), b"existing-valid-summary")

    def test_hash_float_boundary_remains_identical_to_original_sampler(self):
        # Exact integer cutoff would select this digest, but the established
        # Python floating-point bucket rounds to .01 and must reject it.
        digest = (184467440737095519).to_bytes(8, "big") + b"\0" * 24
        with patch("scripts.sample_by_user.hashlib.sha256") as sha:
            sha.return_value.digest.return_value = digest
            self.assertFalse(downloader.is_selected_user("123", 0.01, "stage-0-sampling"))
        sha.assert_called_once_with(b"stage-0-sampling:123")


if __name__ == "__main__":
    unittest.main()
