"""Versioned CSV snapshots shared by the export pipeline and the Agent."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
METRIC_VERSION = "strict-funnel-v2"
RESULT_TABLES = [
    "analysis_event_distribution", "analysis_funnel_overview",
    "analysis_funnel_user", "analysis_funnel_session",
    "analysis_cart_remove_summary", "analysis_brand_funnel_top",
    "analysis_retention_cohort_summary", "analysis_retention_matrix_30d",
    "analysis_repurchase_retention", "analysis_rfm_segment_summary",
    "analysis_rfm_metric_summary", "analysis_rfm_top_users",
    "analysis_metrics_overview", "analysis_metrics_daily",
    "analysis_data_quality_daily",
]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_metadata(path: Path, *, status: str, generated_at=None,
                  metric_version=None, sources=None) -> dict:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        columns = reader.fieldnames
        count = sum(1 for _ in reader)
    return {"status": status, "generated_at": generated_at,
            "metric_version": metric_version, "row_count": count,
            "sha256": sha256(path), "columns": columns,
            "sources": sources or []}


def write_json(path: Path, content: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(content, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    os.replace(temp, path)


def inventory_legacy(out_dir: Path) -> dict:
    """Record provenance without claiming that old files were recomputed now."""
    existing = out_dir / "manifest.json"
    if existing.exists():
        return json.loads(existing.read_text(encoding="utf-8"))
    manifest = {
        "schema_version": 1, "status": "legacy_snapshot",
        "data_recomputed": False, "generated_at": None,
        "inventory_created_at": utc_now(), "metric_version": "legacy-v1",
        "date_range": {"start": "2019-10-01", "end": "2019-11-30"},
        "source": {"kind": "repository_snapshot", "detail":
                   "原仓库结果，生成时间未知，尚未使用修复后的 SQL 重算。"},
        "files": {},
    }
    for path in sorted(out_dir.glob("*.csv")):
        manifest["files"][path.name] = file_metadata(
            path, status="legacy_snapshot", metric_version="legacy-v1")
    for table in RESULT_TABLES:
        manifest["files"].setdefault(table + ".csv", {
            "status": "unavailable", "generated_at": None,
            "metric_version": None, "row_count": 0,
            "reason": "结果文件尚未生成，不能用报告中的近似数字补齐。"})
    write_json(existing, manifest)
    return manifest


def export_snapshot(cursor, out_dir: Path, *, source: dict,
                    validation: dict | None = None) -> dict:
    """Write all tables first, publish a manifest last. Keep a rollback copy."""
    out_dir.mkdir(parents=True, exist_ok=True)
    with publish_lock(out_dir):
        return _export_snapshot(cursor, out_dir, source, validation)


def publish_lock(out_dir: Path):
    from filelock import FileLock
    return FileLock(out_dir.parent / ("." + out_dir.name + ".publish.lock"))


def _export_snapshot(cursor, out_dir, source, validation):
    inventory_legacy(out_dir)
    now = utc_now()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    stage = out_dir.parent / (".snapshot-" + run_id)
    stage.mkdir()
    verified = bool(validation and validation.get("passed"))
    synthetic = bool(source.get("synthetic"))
    status = "synthetic_fixture" if synthetic else ("snapshot" if verified else "legacy_snapshot")
    version = METRIC_VERSION if verified else "unverified-export"
    previous = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    manifest = {
        "schema_version": 1, "run_id": run_id, "status": status,
        "data_recomputed": verified and not synthetic, "generated_at": now,
        "fixture_validation_only": synthetic,
        "metric_version": version, "source": source,
        "date_range": source.get("date_range"),
        "validation": validation, "files": {},
        "sql_sha256": {p.name: sha256(p) for p in sorted((ROOT / "sql").glob("*.sql"))},
    }
    try:
        for table in RESULT_TABLES:
            cursor.execute(f"SELECT * FROM `{table}`")
            columns = [column[0] for column in cursor.description]
            rows = cursor.fetchall()
            # Stable row ordering makes repeated runs easy to compare.
            rows = sorted(rows, key=lambda row: tuple("" if v is None else str(v) for v in row))
            path = stage / (table + ".csv")
            with path.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(columns)
                writer.writerows(rows)
            manifest["files"][path.name] = file_metadata(
                path, status=status, generated_at=now, metric_version=version,
                sources=[source.get("kind", "mysql")])
        # Model output is NOT refreshed by SQL. Keep its own provenance.
        for name, info in previous.get("files", {}).items():
            if name not in manifest["files"] and (out_dir / name).exists():
                if (name == "churn_high_risk_users.csv" and info.get("status") == "snapshot"
                        and source.get("sha256") not in info.get("sources", [])):
                    info = {**info, "status": "legacy_snapshot"}
                manifest["files"][name] = info
        write_json(stage / "manifest.json", manifest)
        backup = out_dir.parent / "snapshot_history" / run_id
        backup.mkdir(parents=True)
        for name in [t + ".csv" for t in RESULT_TABLES] + ["manifest.json"]:
            if (out_dir / name).exists():
                shutil.copy2(out_dir / name, backup / name)
        try:
            for table in RESULT_TABLES:
                os.replace(stage / (table + ".csv"), out_dir / (table + ".csv"))
            os.replace(stage / "manifest.json", out_dir / "manifest.json")
        except Exception:
            for name in [t + ".csv" for t in RESULT_TABLES] + ["manifest.json"]:
                if (backup / name).exists():
                    shutil.copy2(backup / name, out_dir / name)
                elif (out_dir / name).exists():
                    (out_dir / name).unlink()
            raise
        return manifest
    finally:
        # This directory is created here, below the chosen output parent.
        for path in stage.iterdir():
            path.unlink()
        stage.rmdir()


if __name__ == "__main__":
    inventory_legacy(ROOT / "reports" / "sql_outputs")
