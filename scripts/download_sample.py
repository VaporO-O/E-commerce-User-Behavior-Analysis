#!/usr/bin/env python
"""Download official REES46 months with resumable ranges and recreate a user sample.

Files are published only after the complete gzip streams and the known monthly
row counts have been checked. Partial downloads remain in data/raw/download_parts.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import csv
import functools
import gzip
import hashlib
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts.sample_by_user import EXPECTED_COLUMNS, is_selected_user

MONTHS = {
    "2019-Oct": {"url": "https://data.rees46.com/datasets/marketplace/2019-Oct.csv.gz", "rows": 42448764, "sampled_rows": 433555},
    "2019-Nov": {"url": "https://data.rees46.com/datasets/marketplace/2019-Nov.csv.gz", "rows": 67501979, "sampled_rows": 678745},
}
EXPECTED_TOTAL_ROWS = 109950743
EXPECTED_SAMPLE_ROWS = 1112300
EXPECTED_SAMPLE_USERS = 53293
HEADERS = {"User-Agent": "ecommerce-analysis-reproducible-sample/1.0", "Accept-Encoding": "identity"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".part")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def backup_existing(path: Path) -> Path | None:
    if not path.exists():
        return None
    backup = path.with_name(path.name + ".backup-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    shutil.copy2(path, backup)
    return backup


class RangeUnsupported(RuntimeError):
    pass


def probe(url: str) -> dict:
    with requests.get(url, headers={**HEADERS, "Range": "bytes=0-0"}, stream=True, timeout=(20, 60)) as response:
        response.raise_for_status()
        if response.status_code == 206:
            match = re.fullmatch(r"bytes 0-0/(\d+)", response.headers.get("Content-Range", ""))
            if not match or len(response.raw.read(2)) != 1:
                raise ValueError("Invalid byte-range probe response")
            size, ranged = int(match[1]), True
        elif response.status_code == 200:
            size = int(response.headers.get("Content-Length") or 0)
            ranged = False
        else:
            raise ValueError(f"Unexpected probe status {response.status_code}")
        if size <= 0:
            raise ValueError("Source did not provide a valid total file size")
        return {"url": url, "size": size, "etag": response.headers.get("ETag"),
                "last_modified": response.headers.get("Last-Modified"), "range_supported": ranged}


def identity(meta: dict) -> tuple:
    return tuple(meta.get(key) for key in ("url", "size", "etag", "last_modified"))


def verify_identity(response, meta: dict) -> None:
    for field, header in (("etag", "ETag"), ("last_modified", "Last-Modified")):
        if meta.get(field) and response.headers.get(header) and meta[field] != response.headers[header]:
            raise ValueError(f"Source {header} changed during download")


def download_part(meta: dict, directory: Path, start: int, end: int, retries: int) -> dict:
    path = directory / f"{start:012d}-{end:012d}.bin"
    receipt = path.with_suffix(".json")
    expected = end - start + 1
    if path.exists() and receipt.exists() and path.stat().st_size == expected:
        saved = json.loads(receipt.read_text(encoding="utf-8"))
        if saved.get("sha256") == digest_file(path):
            return saved
    headers = {**HEADERS, "Range": f"bytes={start}-{end}"}
    if meta.get("etag") and not meta["etag"].startswith("W/"):
        headers["If-Range"] = meta["etag"]
    elif meta.get("last_modified"):
        headers["If-Range"] = meta["last_modified"]
    temporary = path.with_suffix(".part")
    for attempt in range(retries + 1):
        try:
            with requests.get(meta["url"], headers=headers, stream=True, timeout=(20, 90)) as response:
                response.raise_for_status()
                if response.status_code == 200:
                    raise RangeUnsupported("Server ignored range; switching to a whole-file stream")
                if response.status_code != 206 or response.headers.get("Content-Range") != f"bytes {start}-{end}/{meta['size']}":
                    raise ValueError("Unexpected Content-Range; refusing to concatenate")
                verify_identity(response, meta)
                if response.headers.get("Content-Length") and int(response.headers["Content-Length"]) != expected:
                    raise ValueError("Range Content-Length mismatch")
                total, digest = 0, hashlib.sha256()
                with temporary.open("wb") as stream:
                    for chunk in response.iter_content(1024 * 1024):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > expected:
                            raise ValueError("Range body exceeds declared bounds")
                        stream.write(chunk)
                        digest.update(chunk)
                if total != expected:
                    raise ValueError(f"Incomplete range: {total}/{expected}")
                saved = {"start": start, "end": end, "size": total, "sha256": digest.hexdigest(), "completed_at": now()}
                os.replace(temporary, path)
                write_json(receipt, saved)
                return saved
        except RangeUnsupported:
            raise
        except (requests.RequestException, ValueError, OSError):
            if attempt == retries:
                raise
            time.sleep(min(2 ** attempt, 10))
    raise AssertionError("unreachable")


def download_stream(meta: dict, destination: Path, retries: int) -> str:
    """Whole-file fallback. Never append to a response that ignored a range."""
    temporary = destination.with_suffix(destination.suffix + ".part")
    for attempt in range(retries + 1):
        try:
            with requests.get(meta["url"], headers=HEADERS, stream=True, timeout=(20, 90)) as response:
                response.raise_for_status()
                if response.status_code != 200:
                    raise ValueError("Whole-file fallback did not return HTTP 200")
                verify_identity(response, meta)
                total, last_print, digest = 0, time.monotonic(), hashlib.sha256()
                with temporary.open("wb") as stream:
                    for chunk in response.iter_content(1024 * 1024):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > meta["size"]:
                            raise ValueError("Whole-file response exceeds expected size")
                        stream.write(chunk)
                        digest.update(chunk)
                        if time.monotonic() - last_print >= 20:
                            print(f"{destination.name}: {total:,}/{meta['size']:,} bytes", flush=True)
                            last_print = time.monotonic()
                if total != meta["size"]:
                    raise ValueError("Whole-file response was incomplete")
                os.replace(temporary, destination)
                return digest.hexdigest()
        except (requests.RequestException, ValueError, OSError):
            if attempt == retries:
                raise
            time.sleep(min(2 ** attempt, 10))
    raise AssertionError("unreachable")


def download_month(month: str, raw_dir: Path, workers: int, part_bytes: int, retries: int) -> dict:
    url = MONTHS[month]["url"]
    meta = probe(url)
    directory = raw_dir / "download_parts" / month
    directory.mkdir(parents=True, exist_ok=True)
    manifest_path = directory / "source.json"
    if manifest_path.exists():
        old = json.loads(manifest_path.read_text(encoding="utf-8"))
        if identity(old) != identity(meta) or old.get("part_bytes") != part_bytes:
            raise ValueError(f"{month}: remote identity or part size changed; preserve existing files and choose a new --raw-dir")
    write_json(manifest_path, {**meta, "part_bytes": part_bytes, "checked_at": now()})
    destination = raw_dir / (month + ".csv.gz")
    receipt_path = directory / "completed.json"
    if destination.exists() and receipt_path.exists():
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        if identity(receipt) == identity(meta) and destination.stat().st_size == meta["size"] and digest_file(destination) == receipt.get("sha256"):
            print(f"{month}: complete verified download already exists", flush=True)
            return receipt
    ranges = [(start, min(start + part_bytes - 1, meta["size"] - 1)) for start in range(0, meta["size"], part_bytes)]
    use_stream = not meta["range_supported"]
    if not use_stream:
        print(f"{month}: {meta['size']:,} bytes; {len(ranges)} parts; {workers} workers", flush=True)
        started, last_print, completed_bytes = time.monotonic(), time.monotonic(), 0
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
        futures = {executor.submit(download_part, meta, directory, a, b, retries): (a, b) for a, b in ranges}
        pending = set(futures)
        try:
            while pending:
                done, pending = concurrent.futures.wait(pending, timeout=2, return_when=concurrent.futures.FIRST_COMPLETED)
                for future in done:
                    completed_bytes += future.result()["size"]
                if time.monotonic() - last_print >= 20 or not pending:
                    elapsed = max(0.01, time.monotonic() - started)
                    print(f"{month}: {completed_bytes:,}/{meta['size']:,} verified bytes ({completed_bytes / meta['size']:.1%}), {completed_bytes / elapsed / 1e6:.2f} MB/s", flush=True)
                    last_print = time.monotonic()
        except RangeUnsupported:
            use_stream = True
            for future in pending:
                future.cancel()
        finally:
            executor.shutdown(wait=True, cancel_futures=True)
    if use_stream:
        checksum = download_stream(meta, destination, retries)
    else:
        temporary = destination.with_suffix(destination.suffix + ".part")
        digest = hashlib.sha256()
        with temporary.open("wb") as output:
            for start, end in ranges:
                path = directory / f"{start:012d}-{end:012d}.bin"
                if path.stat().st_size != end - start + 1:
                    raise ValueError("Part size changed before merge")
                with path.open("rb") as source:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        output.write(chunk)
                        digest.update(chunk)
        if temporary.stat().st_size != meta["size"]:
            raise ValueError("Merged gzip size mismatch")
        os.replace(temporary, destination)
        checksum = digest.hexdigest()
    receipt = {**meta, "sha256": checksum, "file": str(destination.resolve()), "completed_at": now(), "gzip_validated": False}
    write_json(receipt_path, receipt)
    return receipt


def sample_months(downloads: list[dict], output: Path, summary_path: Path, rate: float, seed: str, chunksize: int) -> dict:
    import pandas as pd
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".part")
    if len(downloads) != len(MONTHS):
        raise ValueError("Sampling requires all official months")
    selected_users, stats, total, sampled = set(), [], 0, 0
    original_method = rate == .01 and seed == "stage-0-sampling"
    started, last_print = time.monotonic(), time.monotonic()
    selected = functools.lru_cache(maxsize=500000)(lambda user: is_selected_user(user, rate, seed))
    with temporary.open("w", encoding="utf-8", newline="") as out:
        csv.writer(out).writerow(EXPECTED_COLUMNS)
        for month, download in zip(MONTHS, downloads):
            count = kept = 0
            with gzip.open(download["file"], "rt", encoding="utf-8", newline="") as source:
                for frame in pd.read_csv(source, dtype=str, keep_default_na=False, na_filter=False, chunksize=chunksize):
                    if list(frame.columns) != EXPECTED_COLUMNS:
                        raise ValueError(f"{month}: raw columns do not match the project")
                    mask_map = {user: selected(user) for user in frame["user_id"].unique()}
                    subset = frame.loc[frame["user_id"].map(mask_map)]
                    count += len(frame)
                    kept += len(subset)
                    total += len(frame)
                    sampled += len(subset)
                    selected_users.update(subset["user_id"].unique())
                    subset.to_csv(out, index=False, header=False, lineterminator="\r\n")
                    if time.monotonic() - last_print >= 20:
                        print(f"Sampling {month}: input={total:,}, sample={sampled:,}, users={len(selected_users):,}", flush=True)
                        last_print = time.monotonic()
                # pandas consumed the stream to EOF; gzip checked CRC and ISIZE.
                if source.read(1):
                    raise ValueError("Unexpected unread gzip content")
            if count != MONTHS[month]["rows"]:
                raise ValueError(f"{month}: expected {MONTHS[month]['rows']:,} rows, read {count:,}; sample not published")
            if original_method and kept != MONTHS[month]["sampled_rows"]:
                raise ValueError(f"{month}: expected {MONTHS[month]['sampled_rows']:,} sampled rows, found {kept:,}; sample not published")
            stats.append({"month": month, "file": download["file"], "url": download["url"],
                          "compressed_bytes": download["size"], "compressed_sha256": download["sha256"],
                          "rows": count, "sampled_rows": kept, "gzip_validated": True,
                          "etag": download.get("etag"), "last_modified": download.get("last_modified")})
            print(f"Validated {month}: {count:,} raw rows, {kept:,} sampled rows", flush=True)
    if total != EXPECTED_TOTAL_ROWS:
        raise ValueError("Full source row count does not match original two-month dataset")
    original_matches = original_method and sampled == EXPECTED_SAMPLE_ROWS and len(selected_users) == EXPECTED_SAMPLE_USERS
    if original_method and not original_matches:
        raise ValueError("Original sampling parameters did not reproduce the recorded 1,112,300 rows / 53,293 users; sample not published")
    summary = {"method": "stable_hash_by_user_id", "rate": rate, "seed": seed,
               "dry_run": False, "max_rows": None, "input_files": stats,
               "output": str(output.resolve()), "total_rows": total,
               "sampled_rows": sampled, "sampled_users": len(selected_users),
               "sample_sha256": digest_file(temporary), "elapsed_seconds": round(time.monotonic() - started, 2),
               "generated_at": now(), "gzip_validation": "all_months_passed",
               "source_complete": True, "original_sample_reproduced": original_matches}
    previous_summary = backup_existing(summary_path)
    previous_sample = backup_existing(output)
    summary["previous_summary_backup"] = str(previous_summary) if previous_summary else None
    summary["previous_sample_backup"] = str(previous_sample) if previous_sample else None
    try:
        os.replace(temporary, output)
        write_json(summary_path, summary)
    except Exception:
        # Preserve the prior data/provenance pair if publication is interrupted.
        if previous_sample:
            shutil.copy2(previous_sample, output)
        else:
            output.unlink(missing_ok=True)
        if previous_summary:
            shutil.copy2(previous_summary, summary_path)
        else:
            summary_path.unlink(missing_ok=True)
        raise
    for month, download in zip(MONTHS, downloads):
        receipt_path = Path(download["file"]).parent / "download_parts" / month / "completed.json"
        if receipt_path.exists():
            write_json(receipt_path, {**download, "gzip_validated": True, "gzip_validated_at": now()})
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return summary


def completed_downloads(raw_dir: Path) -> list[dict]:
    """Resume sampling without network requests; recheck all stored gzip bytes."""
    receipts = []
    for month in MONTHS:
        path = raw_dir / "download_parts" / month / "completed.json"
        receipt = json.loads(path.read_text(encoding="utf-8"))
        source = (raw_dir / (month + ".csv.gz")).resolve()
        if receipt.get("url") != MONTHS[month]["url"] or Path(receipt["file"]).resolve() != source:
            raise ValueError(f"{month}: stored download source does not match official input")
        if not source.is_file() or source.stat().st_size != receipt["size"] or digest_file(source) != receipt.get("sha256"):
            raise ValueError(f"{month}: completed gzip failed size/hash validation")
        receipts.append(receipt)
    return receipts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=ROOT / "data" / "raw")
    parser.add_argument("--output", type=Path, default=ROOT / "data" / "sample" / "user_behavior_sample.csv")
    parser.add_argument("--summary", type=Path, default=ROOT / "data" / "sample" / "user_behavior_sample_summary.json")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--part-mib", type=int, default=16)
    parser.add_argument("--retries", type=int, default=4)
    parser.add_argument("--rate", type=float, default=.01)
    parser.add_argument("--seed", default="stage-0-sampling")
    parser.add_argument("--chunksize", type=int, default=500000)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--download-only", action="store_true")
    mode.add_argument("--sample-only", action="store_true", help="Use completed verified local gzip files without network requests")
    args = parser.parse_args()
    if not 1 <= args.workers <= 12 or args.part_mib < 1 or args.retries < 0 or args.chunksize < 1 or not 0 < args.rate <= 1:
        parser.error("Use workers 1..12, positive sizes, retries >=0, and rate in (0,1].")
    if args.output.resolve() == args.summary.resolve():
        parser.error("Sample CSV and summary JSON must use different paths.")
    for path in (args.raw_dir, args.output, args.summary):
        resolved = path.resolve()
        if ROOT != resolved and ROOT not in resolved.parents:
            parser.error("All download/output paths must stay inside this project workspace.")
    args.raw_dir.mkdir(parents=True, exist_ok=True)
    downloads = (completed_downloads(args.raw_dir) if args.sample_only else
                 [download_month(month, args.raw_dir, args.workers, args.part_mib * 1024 * 1024, args.retries) for month in MONTHS])
    if not args.download_only:
        sample_months(downloads, args.output, args.summary, args.rate, args.seed, args.chunksize)


if __name__ == "__main__":
    main()
