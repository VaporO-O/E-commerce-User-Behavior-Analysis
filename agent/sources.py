"""Build bounded, normalized SQLite snapshots. Never run user SQL on an upstream DB."""
from contextlib import closing
import csv
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from io import BytesIO, StringIO
import json
import math
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4
from zipfile import ZipFile

MAX_BYTES = 10 * 1024**2
MAX_ROWS = 50000
MAX_TABLES = 20
MAX_FIELDS = 100
MAX_CELLS = 500000


class SourceError(ValueError):
    pass


def identifier(name):
    if not isinstance(name, str) or not name.strip() or len(name) > 100 or re.search(r"[\x00-\x1f]", name):
        raise SourceError("表名和列名须为 1–100 个可显示字符。")
    return '"' + name.replace('"', '""') + '"'


def value(cell):
    if cell is None or cell == "":
        return None
    if isinstance(cell, (bytes, bytearray, memoryview)):
        raise SourceError("不支持二进制字段，请仅提供分析所需的列。")
    if isinstance(cell, (date, datetime)):
        return cell.isoformat()
    if isinstance(cell, bool):
        return int(cell)
    if isinstance(cell, (int, float, Decimal)) and not math.isfinite(cell):
        raise SourceError("数值超出支持范围。")
    if (isinstance(cell, int) and -(2**63) <= cell < 2**63) or isinstance(cell, float):
        return cell
    cell = str(cell)
    if len(cell) > 4096 or "\0" in cell:
        raise SourceError("单元格过长或含有无效字符。")
    return cell


def infer(cells):
    values = [str(v) for v in cells if v is not None]
    if not values:
        return "TEXT"
    if all(re.fullmatch(r"-?(?:0|[1-9]\d*)", v) and -(2**63) <= int(v) < 2**63 for v in values):
        return "INTEGER"
    if all(re.fullmatch(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?", v)
           and math.isfinite(float(v)) and len(v.split(".")[0]) < 17 for v in values):
        return "REAL"
    if all(re.match(r"^\d{4}-\d\d-\d\d(?:[ T]|$)", v) for v in values):
        try:
            for v in values:
                datetime.fromisoformat(v)
            return "DATE"
        except ValueError:
            pass
    return "TEXT"


class Snapshot:
    def __init__(self, db):
        self.db = db
        self.tables = []
        self.cells = 0
        db.execute("PRAGMA max_page_count=8192")

    def add(self, name, headers, records, *, keys=(), relations=()):
        if len(self.tables) >= MAX_TABLES or not 1 <= len(headers) <= MAX_FIELDS:
            raise SourceError("每个数据源最多 20 张表，每张表需要 1–100 列。")
        if name.lower().startswith("sqlite_"):
            raise SourceError("表名不能以 sqlite_ 开头。")
        for field in headers:
            identifier(field)
        if len({h.casefold() for h in headers}) != len(headers):
            raise SourceError("列名不能重复。")
        rows = []
        for record in records:
            if not record:
                continue
            if len(record) != len(headers):
                raise SourceError("数据行与表头列数不一致。")
            self.cells += len(headers)
            if len(rows) >= MAX_ROWS or self.cells > MAX_CELLS:
                raise SourceError("超出快照限制，每表最多 5 万行，合计最多 50 万个单元格。请先缩小范围。")
            rows.append(tuple(value(v) for v in record))
        fields = []
        definitions = []
        for i, h in enumerate(headers):
            kind = infer(r[i] for r in rows)
            fields.append({"name": h, "type": kind, "primary": h in keys})
            definitions.append(identifier(h) + " " + ("TEXT" if kind == "DATE" else kind))
        quoted = identifier(name)
        self.db.execute(f"CREATE TABLE {quoted} ({', '.join(definitions)})")
        placeholders = ",".join("?" for _ in fields)
        self.db.executemany(f"INSERT INTO {quoted} VALUES ({placeholders})", rows)
        self.tables.append({"name": name, "columns": fields, "rows": len(rows), "relations": list(relations)})

    def finish(self):
        if not self.tables:
            raise SourceError("没有找到可用的普通数据表。")
        self.db.commit()
        return self.tables, self.db.serialize()


def csv_table(snapshot, name, raw):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("gb18030")
    reader = csv.reader(StringIO(text, newline=""), strict=True)
    headers = [h.strip() for h in next(reader, [])]
    snapshot.add(name, headers, reader)


def excel_tables(snapshot, raw):
    from openpyxl import load_workbook
    with ZipFile(BytesIO(raw)) as archive:
        if len(archive.infolist()) > 1000 or sum(x.file_size for x in archive.infolist()) > 32 * 1024**2:
            raise SourceError("工作簿解压后过大，请减少工作表或行数。")
    workbook = load_workbook(BytesIO(raw), read_only=True, data_only=False, keep_links=False)
    try:
        for sheet in workbook.worksheets:
            if sheet.sheet_state != "visible":
                continue
            if (sheet.max_column or 0) > MAX_FIELDS or (sheet.max_row or 0) > MAX_ROWS + 1:
                raise SourceError("工作表超过允许的行数或列数。")
            def rows():
                for row in sheet.iter_rows():
                    if any(c.data_type == "f" for c in row):
                        raise SourceError("工作簿含公式，请先粘贴为值后再导入。")
                    yield tuple(c.value for c in row)
            iterator = rows()
            headers = next(iterator, ())
            if any(headers):
                snapshot.add(sheet.title, headers, iterator)
    finally:
        workbook.close()


def sqlite_tables(snapshot, raw):
    if not raw.startswith(b"SQLite format 3\x00"):
        raise SourceError("文件不是有效的 SQLite 数据库。")
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(raw)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_BYTES)
        deadline = time.monotonic() + 10
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        tables = [r[1] for r in db.execute("PRAGMA main.table_list")
                  if r[2] == "table" and not r[1].lower().startswith("sqlite_")]
        for name in sorted(tables):
            table = identifier(name)
            columns = db.execute(f"PRAGMA main.table_xinfo({table})").fetchall()
            if any(c[6] for c in columns):
                raise SourceError("请将生成列或隐藏列物化后导入。")
            keys = [c[1] for c in columns if c[5]]
            fks = [{"column": r[3], "target": r[2], "field": r[4], "group": str(r[0])}
                   for r in db.execute(f"PRAGMA main.foreign_key_list({table})") if r[2] in tables]
            rows = db.execute(f"SELECT * FROM main.{table} LIMIT {MAX_ROWS+1}")
            snapshot.add(name, [c[1] for c in columns], rows, keys=keys, relations=fks)


def import_file(filename, raw):
    if not 0 < len(raw) <= MAX_BYTES:
        raise SourceError("请上传不超过 10 MiB 的非空文件。")
    kind = Path(filename).suffix.lower().lstrip(".")
    if kind not in {"csv", "xlsx", "db", "sqlite", "sqlite3"}:
        raise SourceError("支持 CSV、XLSX 和 SQLite 文件。")
    try:
        with closing(sqlite3.connect(":memory:")) as db:
            snapshot = Snapshot(db)
            if kind == "csv":
                csv_table(snapshot, Path(filename).stem, raw)
            elif kind == "xlsx":
                excel_tables(snapshot, raw)
            else:
                kind = "sqlite"
                sqlite_tables(snapshot, raw)
            return kind, *snapshot.finish()
    except SourceError:
        raise
    except Exception as exc:
        raise SourceError("文件无法解析，请检查编码、表头、容量与格式。") from exc


def save(store, owner, name, kind, tables, blob):
    if not name.strip() or len(name) > 100:
        raise SourceError("请输入 1–100 字的数据源名称。")
    sid = uuid4().hex
    schema = json.dumps(tables, ensure_ascii=False)
    digest = sha256(schema.encode() + blob).hexdigest()
    with store.connect() as db:
        db.execute("""INSERT INTO sources(id, owner, name, kind, version, metadata, data)
                      VALUES(?,?,?,?,?,?,?)""", (sid, owner, name.strip(), kind, digest, schema, blob))
    return get(store, owner, sid)


def get(store, owner, sid=None, *, with_data=False):
    columns = "id, name, kind, version, created, metadata" + (", data" if with_data else "")
    sql = f"SELECT {columns} FROM sources WHERE owner=?"
    with store.connect() as db:
        rows = db.execute(sql + (" AND id=?" if sid else "") + " ORDER BY created DESC,rowid DESC",
                          (owner, sid) if sid else (owner,)).fetchall()
    items = [dict(r) for r in rows]
    for item in items:
        schema = item.pop("metadata")
        if with_data and sha256(schema.encode() + item["data"]).hexdigest() != item["version"]:
            raise SourceError("快照校验失败，请重新导入。")
        item["tables"] = json.loads(schema)
    if sid:
        return items[0] if items else None
    return items
