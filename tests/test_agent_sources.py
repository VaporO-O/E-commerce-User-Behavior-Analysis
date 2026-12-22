"""Offline import, isolation and dynamic plan tests. Never connect to a real provider."""
from contextlib import closing
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import Workbook
from pydantic import ValidationError

from agent import app, dynamic, sources
from agent.api import create_app


CSV = ("日期,地区,金额,代码\n2025-01-01,华东,100,001\n2025-02-01,华东,120,002\n"
       "2025-01-02,华南,230,003\n2025-03-01,New York,130,004\n").encode()


def database():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE markets (id INTEGER PRIMARY KEY, region TEXT);
            CREATE TABLE sales (id INTEGER PRIMARY KEY, market INTEGER REFERENCES markets(id), amount REAL);
            INSERT INTO markets VALUES (1,'north'), (2,'south');
            INSERT INTO sales VALUES (1,1,10.5), (2,1,20), (3,2,40);
            CREATE VIEW ignored AS SELECT * FROM markets;
        """)
        return db.serialize()


class DynamicTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "chat.db"
        self.api = create_app(self.path, app.deterministic_answer)
        self.client = TestClient(self.api)
        self.source = self.upload("销售.csv", CSV)
        self.sid = self.client.post("/api/sessions").json()["id"]

    def upload(self, name, raw):
        r = self.client.post("/api/sources", files={"file": (name, raw)})
        self.assertEqual(r.status_code, 201, r.text[:300])
        return r.json()

    def ask(self, question, **extra):
        r = self.client.post("/api/ask", json={"question": question, "source_id": self.source["id"], **extra})
        self.assertEqual(r.status_code, 200, r.text[:300])
        return r.json()

    def test_csv_schema_and_ranking(self):
        table = self.source["tables"][0]
        self.assertEqual(table["rows"], 4)
        self.assertEqual([c["type"] for c in table["columns"]], ["DATE", "TEXT", "INTEGER", "TEXT"])
        result = self.ask("按地区汇总销售额前2名")
        self.assertEqual(result["tool_trace"], ["query_source"])
        self.assertEqual(result["results"][0]["result"]["rows"], [
            {"dimension": "华南", "result": 230}, {"dimension": "华东", "result": 220}])
        self.assertEqual(result["source"]["version"], self.source["version"])
        self.assertEqual(self.ask("按月汇总金额")["results"][0]["result"]["rows"][0],
                         {"dimension": "2025-01", "result": 330})
        self.assertIn("4", self.ask("共有多少行")["answer"])

    def test_values_are_bound_and_preserve_case(self):
        data = self.ask('地区="New York"的金额合计')
        self.assertEqual(data["parameters"], ["New York"])
        self.assertIn("130", data["answer"])
        self.assertNotIn("New York", data["results"][0]["result"]["sql"])
        self.assertIn("记录数 2", self.ask("金额大于120的记录数")["answer"])
        self.assertEqual(self.ask("华东销售额是多少")["mode"], "clarification")
        self.assertEqual(self.ask("删除表")["results"], [])

    def test_ranking_and_change_dimension(self):
        result = self.ask("哪个地区金额最高", session_id=self.sid)
        self.assertEqual(result["results"][0]["result"]["rows"], [{"dimension":"华南","result":230}])
        changed = self.ask("那按日期呢", session_id=self.sid)
        self.assertIn("2025-01-02", changed["answer"])
        self.assertEqual(changed["context"]["plan"]["metric"], "金额")

    def test_sqlite_declared_keys_and_join(self):
        self.source = self.upload("orders.db", database())
        tables = self.source["tables"]
        self.assertEqual(len(tables), 2)
        self.assertTrue(tables[0]["columns"][0]["primary"])
        self.assertEqual(tables[1]["relations"][0]["target"], "markets")
        data = self.ask("按地区汇总金额")["results"][0]["result"]
        self.assertIn("LEFT JOIN", data["sql"])
        self.assertEqual(data["rows"], [{"dimension":"south","result":40}, {"dimension":"north","result":30.5}])
        self.assertEqual(self.ask("共有多少行")["mode"], "clarification")
        self.assertIn("3", self.ask("共有多少行", table="sales")["answer"])

    def test_excel_only_visible_sheets(self):
        book = Workbook()
        book.active.append(["店铺", "金额"])
        book.active.append(["北店", 18])
        hidden = book.create_sheet("隐藏")
        hidden.sheet_state = "hidden"
        hidden.append(["secret"])
        raw = BytesIO()
        book.save(raw)
        self.source = self.upload("stores.xlsx", raw.getvalue())
        self.assertEqual(len(self.source["tables"]), 1)
        self.assertIn("北店", self.ask("按店铺汇总金额")["answer"])
        book.active.append(["东店","=2+2"])
        raw = BytesIO()
        book.save(raw)
        self.assertEqual(self.client.post("/api/sources", files={"file": ("bad.xlsx",raw.getvalue())}).status_code, 400)

    def test_reject_bad_files_without_partial_data(self):
        for filename, data in [("bad.db", b"not sqlite"), ("malformed.xlsx", b"hello"),
                               ("empty.csv", b""), ("dupe.csv",b"id,id\n1,1"), ("bad.csv",b"a,b\n1"),
                               ("readme.txt",b"hello")]:
            with self.subTest(filename=filename):
                r = self.client.post("/api/sources", files={"file": (filename, data)})
                self.assertEqual(r.status_code, 400)
        self.assertEqual(len(self.client.get("/api/sources").json()["items"]), 1)

    def test_external_sessions_persist_and_never_fall_back_to_builtin(self):
        first = self.ask("按地区汇总金额", session_id=self.sid)
        self.client = TestClient(create_app(self.path, app.deterministic_answer), cookies=dict(self.client.cookies))
        follow = self.client.post("/api/ask", json={"question":"换成前 1 名", "session_id":self.sid}).json()
        self.assertEqual(len(follow["results"][0]["result"]["rows"]), 1)
        self.assertEqual(follow["source"], first["source"])
        self.assertEqual(self.client.post("/api/ask",json={
            "session_id": self.sid,"source_id":None,"question":"GMV"}).status_code,409)
        self.assertEqual(self.client.delete("/api/sources/" + self.source["id"]).status_code,204)
        self.assertEqual(self.client.post("/api/ask",json={"session_id":self.sid,"question":"GMV"}).status_code,404)
        history = self.client.get("/api/sessions/" + self.sid).json()["turns"]
        self.assertEqual(len(history), 2)
        self.assertNotIn("results", history[0])
        self.assertIn("LIMIT 1", history[-1]["sql"][0])

    def test_different_owner_cannot_see_or_query_source(self):
        other = TestClient(self.api)
        self.assertEqual(other.get("/api/sources").json()["items"], [])
        self.assertEqual(other.post("/api/ask",json={"source_id":self.source["id"],"question":"多少行"}).status_code,404)
        self.assertEqual(other.delete("/api/sources/" + self.source["id"]).status_code,404)
        self.assertNotIn("New York", self.client.get("/api/sources").text)

    def test_corrupt_snapshot_fails_closed(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE sources SET data=?", (b"tamper",))
            db.commit()
        self.assertEqual(self.client.post("/api/ask", json={
            "question":"金额合计","source_id":self.source["id"]}).status_code,400)

    def test_only_configured_connections_are_listed(self):
        config = self.path.parent / "test.json"
        config.write_text(json.dumps({"demo":{"kind":"mysql","host":"private","database":"sales","user":"analyst",
                                               "password_env":"EXAMPLE_PASSWORD","tables":["orders"]}}))
        with patch.dict(os.environ, {"AGENT_SOURCES_FILE":str(config)}), patch("agent.connectors.connect") as connect:
            self.assertEqual(self.client.get("/api/source-profiles").json(), [{"name":"demo","kind":"mysql"}])
            self.assertEqual(self.client.post("/api/sources/sync?profile=unknown",headers={"X-Source-Sync":"1"}).status_code,400)
            self.assertEqual(self.client.post("/api/sources/sync?profile=demo").status_code,400)
            connect.assert_not_called()

    @patch.dict(os.environ, {"AGENT_LLM_URL":"http://localhost:10001"})
    @patch("agent.app.call_llm")
    def test_model_is_opt_in_and_receives_no_rows(self, llm):
        question = "按照业务规则计算总收入吧"
        self.assertEqual(self.ask(question)["mode"], "clarification")
        preview = self.client.post("/api/preview",json={"source_id":self.source["id"],"question":question,"use_model":True})
        self.assertEqual(preview.json(), {})
        llm.assert_not_called()
        plan = {"table":"销售", "metric":"金额", "aggregate":"sum", "group_by":"地区"}
        llm.return_value = {"choices":[{"message":{"tool_calls":[{"function":{
            "name":"aggregate", "arguments":json.dumps(plan)}}]}}]}
        result = self.ask(question, use_model=True)
        self.assertEqual(result["mode"], "source_model")
        self.assertIn("New York", result["answer"])
        payload = str(llm.call_args.args[2])
        self.assertNotIn("New York", payload)
        self.assertNotIn("华东", payload)
        self.assertIn("金额", payload)

    def test_plan_guard(self):
        for kwargs in [dict(table="sqlite_master",metric="金额",aggregate="sum"),
                       dict(table="销售",metric="invalid",aggregate="sum"),
                       dict(table="销售",metric="地区",aggregate="avg")]:
            with self.assertRaises(sources.SourceError):
                dynamic.compile_plan(dynamic.Plan(**kwargs), self.source["tables"])
        for data in [{"limit":51},{"sql":"SELECT 1"},{"aggregate":"write"}]:
            with self.assertRaises(ValidationError):
                dynamic.Plan(**({"table":"销售","aggregate":"count"} | data))

    def test_quote_identifiers_and_values(self):
        self.source = self.upload('sales.csv', b'place,"odd""name"\nWest,42\n')
        result = self.ask('place="West"的odd"name合计')
        self.assertIn("42",result["answer"])
        self.assertIn('"odd""name"',result["results"][0]["result"]["sql"])
