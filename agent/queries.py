"""Read-only, bounded analytics over a single verified aggregate per query."""
from __future__ import annotations

import math
import re
import sqlite3
import time
from contextlib import closing
from datetime import date

from agent import catalog

TABLES = {
    "daily": ("analysis_metrics_daily.csv", "dt dau new_users events view_users cart_users purchase_users orders gmv paying_user_rate aov arppu"),
    "brands": ("analysis_brand_funnel_top.csv", "brand view_users cart_users purchase_users view_to_cart_rate cart_to_purchase_rate view_to_purchase_rate"),
    "rfm": ("analysis_rfm_segment_summary.csv", "user_segment users user_ratio segment_monetary monetary_ratio avg_recency_days avg_frequency avg_monetary"),
    "quality": ("analysis_data_quality_daily.csv", "dt events active_users purchase_events purchase_users gmv orders aov quality_status review_window"),
}
MAX_ROWS = 50
FUNCTIONS = {"min", "max", "sum", "avg", "count", "round", "abs", "substr", "substring", "nullif", "coalesce"}
DESCRIPTION = (
    "按业务问题生成一条 SQLite SELECT，支持单表筛选、分组、排序、聚合。必须使用真实列，不要 SELECT *。"
    "daily 和 quality 已按问题时间预筛，dt 为 YYYY-MM-DD。brands 仅含全期头部品牌，rfm 为全期。"
    "逐日人数、订单和比率不可相加。最多返回 50 行。表结构："
    + "；".join(f"{name}({cols.replace(' ', ', ')})" for name, (_, cols) in TABLES.items())
)


def validated_sql(sql):
    from sqlglot import exp, parse
    from sqlglot.errors import SqlglotError

    if not isinstance(sql, str) or not 1 <= len(sql) <= 2000:
        raise ValueError("SQL 长度应为 1 到 2000 字符")
    try:
        statements = parse(sql, dialect="sqlite")
    except (SqlglotError, RecursionError) as exc:
        raise ValueError("SQL 解析失败") from exc
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        raise ValueError("仅允许一条 SELECT")
    statement = statements[0]
    tables = list(statement.find_all(exp.Table))
    if len(tables) != 1 or tables[0].db or tables[0].catalog or tables[0].name not in TABLES:
        raise ValueError("请选择一张已发布的汇总表")
    table = tables[0].name
    allowed = set(TABLES[table][1].split())
    aliases = {field.alias for field in statement.expressions if field.alias}
    nodes = list(statement.walk())
    if len(nodes) > 150 or len(statement.expressions) > 12:
        raise ValueError("查询过于复杂")
    for node in nodes:
        if isinstance(node, (exp.Star, exp.With, exp.Subquery, exp.Join, exp.Window, exp.Into,
                             exp.Offset, exp.Placeholder, exp.Parameter, exp.SetOperation)):
            raise ValueError("不支持通配符、子查询、多表或窗口查询")
        if isinstance(node, exp.Column) and node.name not in allowed | aliases:
            raise ValueError("字段不在该表公开列中")
        if isinstance(node, exp.Func):
            function = node.name if isinstance(node, exp.Anonymous) else node.sql_name()
            if function.lower() not in FUNCTIONS and not isinstance(node, (exp.And, exp.Or)):
                raise ValueError("不支持该函数")
        if isinstance(node, exp.Sum) and table in {"daily", "quality"}:
            columns = list(node.find_all(exp.Column))
            if not columns or any(c.name not in {"gmv", "events", "purchase_events"} for c in columns):
                raise ValueError("跨日仅可累加 GMV 和事件数")
    for field in statement.expressions:
        if not any(c.name in allowed for c in field.find_all(exp.Column)):
            raise ValueError("每个输出字段必须引用实际业务列")
        if field.alias in allowed and not (isinstance(field.this, exp.Column) and field.this.name == field.alias):
            raise ValueError("计算字段请使用与原指标不同的别名")
    limit = statement.args.get("limit")
    if limit and (not isinstance(limit.expression, exp.Literal) or not limit.expression.is_int
                  or not 1 <= int(limit.expression.this) <= MAX_ROWS):
        raise ValueError("LIMIT 必须为 1 到 50 之间的整数")
    if not limit:
        statement = statement.limit(MAX_ROWS)
    return table, statement.sql(dialect="sqlite", comments=False)


def execute(sql, table, rows):
    columns = TABLES[table][1].split()
    fields = ", ".join(f'"{name}"' for name in columns)
    placeholders = ", ".join("?" for _ in columns)

    def authorize(action, first, second, database, trigger):
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ and first == table and second in columns:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and second.lower() in FUNCTIONS:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    with closing(sqlite3.connect(":memory:")) as connection:
        connection.execute(f'CREATE TABLE "{table}" ({fields})')
        connection.executemany(f'INSERT INTO "{table}" VALUES ({placeholders})',
                               (tuple(row[col] for col in columns) for row in rows))
        connection.execute("PRAGMA query_only = ON")
        connection.set_authorizer(authorize)
        deadline = time.monotonic() + 1
        connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 500)
        connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)
        try:
            cursor = connection.execute(sql)
            keys = [item[0] for item in cursor.description]
            if len(set(keys)) != len(keys):
                raise ValueError("重复列名需要指定不同别名")
            records = cursor.fetchmany(MAX_ROWS + 1)
        except sqlite3.Error as exc:
            raise ValueError("查询未通过只读执行检查，请核对列名、函数和筛选条件") from exc
    if len(records) > MAX_ROWS or any(isinstance(v, bytes) or isinstance(v, float) and not math.isfinite(v)
                                      for row in records for v in row):
        raise ValueError("查询超出可展示范围")
    return [dict(zip(keys, row)) for row in records]


def is_exploratory(question):
    return bool(re.search(r"品牌|每月|按月|月度|最多|最低|最高|排行|排名|各天|每天的|分别|比较|对比|高于|低于|大于|小于|超过|top\s*\d+|前\s*\d+", question, re.I))


def example_id(question, query):
    """Explicit intent gates: a similarity score never grants permission to run SQL."""
    text = re.sub(r"\s+", "", catalog.normalize(question).lower())
    rank = re.search(r"(?:前|top)\d+|最高|最低|最大|最小|排行|排名", text)
    if "品牌" in text and (rank or "最多" in text):
        if "gmv" in text or re.search("最低|最小", text):
            return None
        if "转化" in text:
            return "brand_rate"
        return "brand_views" if "浏览" in text else "brand_buyers"
    if "rfm" in text and rank and "消费" in text and not re.search("最低|最小", text):
        return "rfm_top"
    if re.search("哪些日期|哪几天|哪一天|哪些天|列出", text) and re.search(
            "购买事件为[零0]|没有购买事件|零购买日|没有成交", text) and not re.search("原因|归因|异常", text):
        return "zero_purchase"
    if "gmv" not in text:
        return None
    if any(word in text for word in ("按月", "每月", "月度")):
        return "monthly"
    if "start_date" in query and any(word in text for word in ("分别", "对比", "比较", "相差")):
        return "compare"
    if rank:
        return "gmv_bottom" if re.search("最低|最小", text) else "gmv_top"
    return None


def suggested_sql(question, query):
    key = example_id(question, query)
    if not key:
        return None
    from sqlglot import exp, parse_one
    sql = catalog.EXAMPLES[key]["sql"]
    statement = parse_one(sql, dialect="sqlite")
    if key == "compare":
        dates = [date.fromisoformat(query[k]).isoformat() for k in ("start_date", "end_date")]
        statement.find(exp.In).set("expressions", [exp.Literal.string(d) for d in dates])
    if statement.args.get("limit"):
        count = re.search(r"(?:前|top)\s*(\d+)", question, re.I)
        n = min(MAX_ROWS, max(1, int(count[1]))) if count else 1
        statement = statement.limit(n)
    return statement.sql(dialect="sqlite")
