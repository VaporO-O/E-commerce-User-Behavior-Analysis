#!/usr/bin/env python
"""Recompute SQL outputs in a NEW database, verify, then publish CSVs.

Use an existing clean source table or a raw-format sample CSV. Credentials are
read from MYSQL_PWD (or a hidden terminal prompt), never stored in receipts.
"""
from __future__ import annotations

import argparse
import csv
import getpass
import json
import os
import re
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.sample_by_user import EXPECTED_COLUMNS
from scripts.snapshot import ROOT, export_snapshot, sha256


def identifier(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", value):
        raise ValueError("Database/table names must contain only letters, digits and underscores.")
    return f"`{value}`"


def statements(sql: str):
    """Split the repository's plain SQL, respecting quoted semicolons/comments."""
    token, quote, i = [], None, 0
    while i < len(sql):
        c = sql[i]
        if quote:
            token.append(c)
            if c == "\\" and i + 1 < len(sql):
                i += 1
                token.append(sql[i])
            elif c == quote:
                if i + 1 < len(sql) and sql[i + 1] == quote:
                    i += 1
                    token.append(sql[i])
                else:
                    quote = None
        elif c in "'\"`":
            quote = c
            token.append(c)
        elif sql.startswith("--", i) and (i + 2 == len(sql) or sql[i + 2].isspace()):
            end = sql.find("\n", i)
            i = len(sql) if end < 0 else end
            token.append("\n")
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            if end < 0:
                raise ValueError("Unclosed SQL comment")
            i = end + 1
            token.append(" ")
        elif c == ";":
            if "".join(token).strip():
                yield "".join(token).strip()
            token = []
        else:
            token.append(c)
        i += 1
    if quote:
        raise ValueError("Unclosed SQL string")
    if "".join(token).strip():
        yield "".join(token).strip()


def run_sql(cursor, name: str, database: str) -> list[dict]:
    text = (ROOT / "sql" / name).read_text(encoding="utf-8-sig")
    output = []
    for statement in statements(text):
        # Only redirect the database declaration and USE, not arbitrary data.
        statement = re.sub(r"(?i)\b(CREATE DATABASE IF NOT EXISTS|USE)\s+ecommerce_analysis\b",
                           lambda m: m[1] + " " + identifier(database), statement)
        cursor.execute(statement)
        if cursor.description:
            cols = [col[0] for col in cursor.description]
            output.extend(dict(zip(cols, row)) for row in cursor.fetchall())
    print(f"Executed {name}", flush=True)
    return output


def import_sample(cursor, path: Path) -> int:
    # Parameterized inserts also work when LOCAL INFILE is disabled.
    sql = "INSERT INTO user_behavior_raw (" + ",".join(EXPECTED_COLUMNS) + ") VALUES (" + ",".join(["%s"] * 9) + ")"
    count, batch = 0, []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != EXPECTED_COLUMNS:
            raise ValueError("Sample CSV columns do not match scripts/sample_by_user.py")
        for row in reader:
            batch.append(tuple(row[key] for key in EXPECTED_COLUMNS))
            if len(batch) >= 5000:
                cursor.executemany(sql, batch)
                count += len(batch)
                batch.clear()
                if count % 100000 == 0:
                    print(f"Imported {count:,} rows", flush=True)
        if batch:
            cursor.executemany(sql, batch)
            count += len(batch)
    return count


def validate_results(cursor, boundary: list[dict]) -> dict:
    checks = []

    def check(name, ok, detail):
        checks.append({"name": name, "passed": bool(ok), "detail": detail})

    check("funnel_boundary", any(r.get("test_status") == "PASS" for r in boundary), boundary)
    for table, count in [("analysis_funnel_user", "users"), ("analysis_funnel_session", "sessions")]:
        cursor.execute(f"SELECT {count} FROM {table} ORDER BY stage_order")
        values = [int(row[0] or 0) for row in cursor.fetchall()]
        check(table + "_monotonic", len(values) == 3 and values[0] >= values[1] >= values[2] >= 0, values)
    cursor.execute("SELECT COUNT(*), COUNT(DISTINCT user_id), MIN(event_date_utc), MAX(event_date_utc), ROUND(SUM(CASE WHEN event_type='purchase' THEN price ELSE 0 END),2) FROM user_behavior_clean")
    clean_rows, users, start, end, raw_gmv = cursor.fetchone()
    check("nonempty_source", clean_rows > 0 and users > 0, {"clean_rows": clean_rows, "users": users})
    cursor.execute("SELECT SUM(events), SUM(gmv), COUNT(*) FROM analysis_metrics_daily")
    daily_events, daily_gmv, days = cursor.fetchone()
    cursor.execute("SELECT total_users, gmv, orders, paying_users, aov, arppu, repeat_buyers FROM analysis_metrics_overview")
    overview_users, overview_gmv, orders, buyers, aov, arppu, repeat_buyers = cursor.fetchone()
    cursor.execute("SELECT COUNT(DISTINCT user_id), COUNT(DISTINCT user_session) FROM user_behavior_clean WHERE event_type='purchase'")
    source_buyers, source_orders = cursor.fetchone()
    cursor.execute("SELECT COUNT(*) FROM (SELECT user_id FROM user_behavior_clean WHERE event_type='purchase' GROUP BY user_id HAVING COUNT(DISTINCT user_session)>=2) u")
    source_repeat = cursor.fetchone()[0]
    check("purchase_counts_reconcile", (buyers, orders, repeat_buyers) == (source_buyers, source_orders, source_repeat),
          {"buyers": buyers, "orders": orders, "repeat_buyers": int(repeat_buyers or 0)})
    if source_buyers and source_orders:
        from decimal import ROUND_HALF_UP
        expected_aov = (raw_gmv / source_orders).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        expected_arppu = (raw_gmv / source_buyers).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        check("purchase_rates_reconcile", aov == expected_aov and arppu == expected_arppu,
              {"aov": str(aov), "expected_aov": str(expected_aov), "arppu": str(arppu), "expected_arppu": str(expected_arppu)})
    cursor.execute("SELECT SUM(segment_monetary) FROM analysis_rfm_segment_summary")
    rfm_gmv = cursor.fetchone()[0]
    check("gmv_reconciles", raw_gmv == daily_gmv == overview_gmv == rfm_gmv,
          {k: str(v) for k, v in {"source": raw_gmv, "daily": daily_gmv, "overview": overview_gmv, "rfm": rfm_gmv}.items()})
    check("events_users_reconcile", clean_rows == daily_events and users == overview_users,
          {"source_events": clean_rows, "daily_events": int(daily_events), "users": users})
    cursor.execute("SELECT COUNT(*) FROM analysis_data_quality_daily q JOIN analysis_metrics_daily d ON q.dt=d.dt WHERE q.events=d.events AND q.gmv=d.gmv AND q.purchase_users=d.purchase_users")
    matching_days = cursor.fetchone()[0]
    check("quality_metrics_reconcile", matching_days == days, {"matching_days": matching_days, "days": days})
    # Exact decomposition uses unrounded components, not displayed 2-digit rates.
    if users and buyers and orders:
        reconstructed = Decimal(users) * (Decimal(buyers) / users) * (Decimal(orders) / buyers) * (overview_gmv / orders)
        check("gmv_decomposition", abs(reconstructed - overview_gmv) < Decimal("0.01"), str(reconstructed))
    result = {"passed": all(c["passed"] for c in checks), "checks": checks,
              "source_stats": {"clean_rows": clean_rows, "users": users,
                               "date_range": {"start": str(start), "end": str(end)}}}
    if not result["passed"]:
        raise ValueError("Validation failed: " + str([c for c in checks if not c["passed"]]))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--sample", type=Path, help="Raw-format user sample CSV")
    source.add_argument("--source-database", help="Existing database with user_behavior_clean (read only)")
    parser.add_argument("--host", default=os.getenv("MYSQL_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("MYSQL_PORT", "3306")))
    parser.add_argument("--user", default=os.getenv("MYSQL_USER", "root"))
    parser.add_argument("--target-database", default="codex_ecommerce_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S"))
    parser.add_argument("--out-dir", type=Path, default=ROOT / "reports" / "sql_outputs")
    parser.add_argument("--report-dir", type=Path, help="Defaults to reports/current_analysis for production, otherwise next to --out-dir")
    parser.add_argument("--synthetic", action="store_true", help="Mark fixture data and prohibit publishing into project results")
    parser.add_argument("--no-prompt", action="store_true", help="Use MYSQL_PWD or an empty password without prompting")
    args = parser.parse_args()
    identifier(args.target_database)
    if args.source_database:
        identifier(args.source_database)
    if args.synthetic and args.out_dir.resolve() == (ROOT / "reports" / "sql_outputs").resolve():
        parser.error("Synthetic fixtures must use a separate --out-dir.")
    if args.sample and not args.sample.is_file():
        parser.error(f"Sample CSV is missing: {args.sample}")
    import pymysql
    password = os.environ.get("MYSQL_PWD")
    if password is None:
        password = "" if args.no_prompt else getpass.getpass("MySQL password: ")
    connection = pymysql.connect(host=args.host, port=args.port, user=args.user,
                                 password=password, charset="utf8mb4", autocommit=True)
    source_info = {"kind": "synthetic_fixture" if args.synthetic else ("sample_csv" if args.sample else "mysql_clean_table"),
                   "database": args.target_database, "synthetic": args.synthetic}
    try:
        with connection.cursor() as cursor:
            # Claim the name atomically before 01 runs its table initialization.
            cursor.execute("CREATE DATABASE " + identifier(args.target_database)
                           + " DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
            run_sql(cursor, "01_create_table.sql", args.target_database)
            if args.sample:
                source_info.update({"file": args.sample.name, "sha256": sha256(args.sample),
                                    "raw_rows": import_sample(cursor, args.sample)})
                summary_path = args.sample.with_name(args.sample.stem + "_summary.json")
                if summary_path.is_file():
                    summary = json.loads(summary_path.read_text(encoding="utf-8-sig"))
                    if summary.get("sample_sha256") == source_info["sha256"]:
                        source_info["sampling"] = summary
                run_sql(cursor, "03_cleaning.sql", args.target_database)
            else:
                columns = "event_time_utc,event_date_utc,event_hour_utc,event_weekday_utc,event_type,product_id,category_id,category_code,brand,price,user_id,user_session"
                cursor.execute(f"INSERT INTO user_behavior_clean ({columns}) SELECT {columns} FROM " + identifier(args.source_database) + ".user_behavior_clean")
                cursor.execute("ALTER TABLE user_behavior_clean ADD INDEX idx_clean_user_time(user_id,event_time_utc), ADD INDEX idx_clean_purchase_cover(event_type,user_id,event_time_utc,price)")
                source_info["source_database"] = args.source_database
            # Session funnels also join by session; this does not affect metrics.
            cursor.execute("ALTER TABLE user_behavior_clean ADD INDEX idx_clean_session_event_time(user_session,event_type,event_time_utc)")
            for name in ["05_funnel.sql", "06_retention.sql", "07_rfm.sql", "08_metrics.sql", "09_data_quality.sql"]:
                run_sql(cursor, name, args.target_database)
            boundary = run_sql(cursor, "10_funnel_test.sql", args.target_database)
            validation = validate_results(cursor, boundary)
            source_info.update(validation["source_stats"])
            manifest = export_snapshot(cursor, args.out_dir, source=source_info, validation=validation)
            from scripts.sync_analysis import sync_analysis
            report_dir = args.report_dir or (
                ROOT / "reports" / "current_analysis" if args.out_dir.resolve() == (ROOT / "reports" / "sql_outputs").resolve()
                else args.out_dir.parent / "current_analysis")
            sync_analysis(args.out_dir, report_dir,
                          baseline_dir=args.out_dir.parent / "snapshot_history" / manifest["run_id"])
            print(f"Validated output: {args.out_dir}", flush=True)
            print(f"Source retained in database: {args.target_database}", flush=True)
    finally:
        connection.close()


if __name__ == "__main__":
    main()
