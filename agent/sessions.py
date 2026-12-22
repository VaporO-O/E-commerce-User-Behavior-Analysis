"""One SQLite transaction per completed turn. Never lock the DB during inference."""
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from uuid import uuid4


class StaleTurn(Exception):
    pass


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


class SessionStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
                    revision INTEGER NOT NULL DEFAULT 0, context TEXT NOT NULL DEFAULT '{}',
                    updated TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
                CREATE INDEX IF NOT EXISTS by_owner ON sessions(owner, updated DESC);
                CREATE TABLE IF NOT EXISTS sources (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL,
                    version TEXT NOT NULL, metadata TEXT NOT NULL, data BLOB NOT NULL,
                    created TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
                CREATE INDEX IF NOT EXISTS sources_owner ON sources(owner, created DESC);
                CREATE TABLE IF NOT EXISTS turns (
                    session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
                    revision INTEGER, payload TEXT NOT NULL, PRIMARY KEY(session_id, revision)
                );
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db
        finally:
            db.close()

    def create(self, owner):
        sid = uuid4().hex
        with self.connect() as db:
            db.execute("INSERT INTO sessions(id, owner) VALUES (?,?)", (sid, owner))
        return self.read(owner, sid, history=True)

    def recent(self, owner):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT id, title, revision, updated FROM sessions WHERE owner=? ORDER BY updated DESC, rowid DESC",
                (owner,))]

    def read(self, owner, sid, history=False):
        with self.connect() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT id, title, revision, updated, context FROM sessions WHERE id=? AND owner=?",
                             (sid, owner)).fetchone()
            if not row:
                return None
            state = dict(row)
            state["context"] = json.loads(row["context"])
            if history:
                state["turns"] = [json.loads(r[0]) for r in db.execute(
                    "SELECT payload FROM turns WHERE session_id=? ORDER BY revision", (sid,))]
            return state

    def append(self, owner, state, turn, context):
        # Keep evidence links and executed SQL, never persist raw tool samples or provider payloads.
        saved = {k: turn[k] for k in (
            "question", "resolved_question", "answer", "mode", "query", "choices", "evidence",
            "tool_trace", "workflow", "tokens", "fallback_reason", "answer_source", "input_error", "knowledge",
            "source", "parameters", "analysis", "charts", "trace_id"
        ) if k in turn}
        saved["sql"] = [item["result"]["sql"] for item in turn.get("results", []) if item["result"].get("sql")]
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if context.get("source_id") and not db.execute(
                    "SELECT 1 FROM sources WHERE owner=? AND id=?", (owner, context["source_id"])).fetchone():
                raise StaleTurn
            changed = db.execute("""
                UPDATE sessions SET context=?, revision=revision+1,
                    title=CASE WHEN revision=0 THEN ? ELSE title END,
                    updated=strftime('%Y-%m-%dT%H:%M:%fZ','now')
                WHERE id=? AND owner=? AND revision=?
            """, (encode(context), turn["question"][:48], state["id"], owner, state["revision"]))
            if not changed.rowcount:
                raise StaleTurn
            db.execute("INSERT INTO turns VALUES (?,?,?)",
                       (state["id"], state["revision"] + 1, encode(saved)))

    def delete(self, owner, sid):
        with self.connect() as db:
            return db.execute("DELETE FROM sessions WHERE owner=? AND id=?", (owner, sid)).rowcount
