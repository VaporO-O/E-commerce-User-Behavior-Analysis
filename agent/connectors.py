"""Opt-in server profiles. Browser input can select a name, never a host, path or SQL."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

from agent.sources import MAX_ROWS, MAX_TABLES, Snapshot, SourceError, identifier


def profiles():
    location = os.getenv("AGENT_SOURCES_FILE")
    if not location:
        return {}
    try:
        items = json.loads(Path(location).read_text(encoding="utf-8-sig"))
        if not isinstance(items, dict):
            raise ValueError
        for name, entry in items.items():
            identifier(name)
            if entry["kind"] not in ("postgresql", "mysql") or not isinstance(entry["tables"], list):
                raise ValueError
            if not 1 <= len(entry["tables"]) <= MAX_TABLES:
                raise ValueError
            for field in ("host", "user", "database", "password_env"):
                if not isinstance(entry[field], str) or not entry[field]:
                    raise ValueError
            for table in entry["tables"]:
                identifier(table)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SourceError("数据源配置无效，请检查 AGENT_SOURCES_FILE。") from exc
    return items


def connect(config):
    password = os.environ[config["password_env"]]
    pg = config["kind"] == "postgresql"
    common = dict(host=config["host"], port=int(config.get("port", 5432 if pg else 3306)),
                  user=config["user"], password=password, connect_timeout=5)
    if pg:
        import psycopg
        return psycopg.connect(**common, dbname=config["database"], sslmode=config.get("sslmode", "prefer"),
                                options="-c statement_timeout=10000 -c default_transaction_read_only=on")
    import pymysql
    return pymysql.connect(**common, database=config["database"], charset="utf8mb4",
                           read_timeout=10, local_infile=False, ssl_ca=config.get("ssl_ca"),
                           ssl_verify_identity=bool(config.get("ssl_ca")))


def copy_table(cursor, snapshot, config, table):
    pg = config["kind"] == "postgresql"
    schema = config.get("schema", "public") if pg else config["database"]
    quote = identifier if pg else lambda s: "\x60" + s.replace("\x60", "\x60\x60") + "\x60"
    cursor.execute("SELECT table_type FROM information_schema.tables WHERE table_schema=%s AND table_name=%s",
                   (schema, table))
    row = cursor.fetchone()
    if not row or row[0] != "BASE TABLE":
        raise SourceError("配置中包含不可见的表或非普通表。")
    cursor.execute("""SELECT column_name FROM information_schema.columns
                      WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position""", (schema, table))
    headers = [r[0] for r in cursor.fetchall()]
    if pg:
        cursor.execute("""
            SELECT k.column_name, c.constraint_type, k.constraint_name, ref.table_name, ref.column_name,
                   ref.table_schema
            FROM information_schema.key_column_usage k
            JOIN information_schema.table_constraints c
              USING (constraint_catalog,constraint_schema,constraint_name,table_schema,table_name)
            LEFT JOIN information_schema.referential_constraints fk
              ON fk.constraint_schema=k.constraint_schema AND fk.constraint_name=k.constraint_name
            LEFT JOIN information_schema.key_column_usage ref
              ON ref.constraint_schema=fk.unique_constraint_schema AND ref.constraint_name=fk.unique_constraint_name
              AND ref.ordinal_position=k.position_in_unique_constraint
            WHERE k.table_schema=%s AND k.table_name=%s""", (schema, table))
    else:
        cursor.execute("""
            SELECT column_name, IF(constraint_name='PRIMARY','PRIMARY KEY','FOREIGN KEY'),
                   constraint_name, referenced_table_name, referenced_column_name, referenced_table_schema
            FROM information_schema.key_column_usage WHERE table_schema=%s AND table_name=%s""", (schema, table))
    constraints = cursor.fetchall()
    keys = [c[0] for c in constraints if c[1] == "PRIMARY KEY"]
    relations = [{"column": col, "group": group, "target": target, "field": field}
                 for col, kind, group, target, field, namespace in constraints
                 if kind == "FOREIGN KEY" and target in config["tables"] and namespace == schema]
    columns = ", ".join(quote(h) for h in headers)
    cursor.execute(f"SELECT {columns} FROM {quote(schema)}.{quote(table)} LIMIT {MAX_ROWS+1}")
    snapshot.add(table, headers, cursor, keys=keys, relations=relations)


def sync(name):
    config = profiles().get(name)
    if not config:
        raise SourceError("未找到已授权的数据源配置。")
    try:
        with closing(connect(config)) as conn, conn.cursor() as cursor, closing(sqlite3.connect(":memory:")) as db:
            if config["kind"] == "mysql":
                cursor.execute("START TRANSACTION READ ONLY")
            else:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            snapshot = Snapshot(db)
            for table in config["tables"]:
                copy_table(cursor, snapshot, config, table)
            conn.rollback()
            return config["kind"], *snapshot.finish()
    except SourceError:
        raise
    except Exception:
        raise SourceError("同步失败，请检查驱动、只读账号、表权限和连接配置。") from None
