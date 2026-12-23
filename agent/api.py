"""Local FastAPI service for the dashboard, single questions and resumable chats."""
from hashlib import sha256
from contextlib import asynccontextmanager
import os
import secrets

from fastapi import FastAPI, HTTPException, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from agent import app, connectors, dialogue, dynamic, knowledge, sources, visuals
from agent.plan_cache import web_plans
from agent.evaluation import EvaluationCenter, archive
from agent.observability import Monitor, collect, observed
from agent.sessions import SessionStore, StaleTurn


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    question: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    revision: int | None = Field(default=None, ge=0)
    source_id: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    table: str | None = Field(default=None, min_length=1, max_length=100)
    use_model: bool = False


def create_app(db_path=None, answer_fn=None):
    monitor = Monitor()
    center = EvaluationCenter()

    @asynccontextmanager
    async def lifespan(_):
        try:
            yield
        finally:
            monitor.close()

    api = FastAPI(title="Commerce Signal Desk", version="1.0", lifespan=lifespan)
    store = SessionStore(db_path or os.getenv("AGENT_DB_PATH") or app.ROOT / "tmp/agent_runtime/chats.sqlite3")
    answer = answer_fn or web_plans.answer

    @api.middleware("http")
    async def local_request(request: Request, call_next):
        if request.method == "POST" and request.url.path.rstrip("/") == "/api/sources":
            size = request.headers.get("content-length", "")
            if not size.isdecimal() or len(size) > 9 or int(size) > sources.MAX_BYTES + 65536:
                return JSONResponse({"error": "请上传不超过 10 MiB 的文件。"}, 413)
        if request.method == "POST" and request.url.path in {"/api/ask", "/api/preview"}:
            size = request.headers.get("content-length", "")
            if not size.isdecimal() or len(size) > 6 or not 0 < int(size) <= 16384:
                return JSONResponse({"error": "请求体长度无效"}, 400)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @api.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        if request.url.path.startswith("/api/sources"):
            return JSONResponse({"error": "请检查文件格式和数据源名称。"}, 400)
        if request.url.path == "/api/knowledge":
            return JSONResponse({"error": "检索词不超过 300 字，limit 范围为 1–50。"}, 400)
        return JSONResponse({"error": "请提供 1–4000 字的问题，并检查会话与数据源参数。"}, 400)

    @api.exception_handler(sources.SourceError)
    async def source_error(request, exc):
        return JSONResponse({"error": str(exc)}, 400)

    @api.exception_handler(HTTPException)
    async def failed(request, exc):
        return JSONResponse({"error": exc.detail}, exc.status_code)

    @api.exception_handler(StaleTurn)
    async def stale(request, exc):
        return JSONResponse({"error": "会话已更新或已删除，请刷新后重试。"}, 409)

    @api.exception_handler(Exception)
    async def unexpected(request, exc):
        return JSONResponse({"error": "请求处理失败，请检查服务日志。"}, 500)

    @api.get("/")
    def home():
        return FileResponse(app.STATIC / "index.html")

    @api.get("/chat.js")
    def chat_script():
        return FileResponse(app.STATIC / "chat.js", media_type="text/javascript")

    api.mount("/assets", StaticFiles(directory=app.STATIC / "assets"), name="assets")

    @api.get("/api/health")
    def health():
        return {"ok": True, "llm_enabled": app.model_configured(),
                "snapshot_status": app.read_manifest().get("status", "legacy_snapshot")}

    api.get("/api/dashboard")(app.dashboard)

    @api.get("/api/knowledge")
    def library(q: str = Query("", max_length=300), kind: str = "", limit: int = Query(8, ge=1, le=50)):
        if kind and kind not in knowledge.KINDS:
            raise HTTPException(400, "知识类型无效")
        corpus = knowledge.index()
        counts = {k: sum(d["kind"] == k for d in corpus.entries) for k in knowledge.KINDS}
        items = corpus.search(q, limit, kind) if q.strip() else [
            d for d in corpus.entries if not kind or d["kind"] == kind][:limit]
        return {"version": corpus.version, "counts": counts, "items": items}

    @api.get("/evidence/{path:path}")
    def evidence(path: str):
        target = (app.ROOT / path).resolve()
        if app.ROOT not in target.parents or not app.evidence_allowed(target) or not target.is_file():
            raise HTTPException(404, "证据文件不存在")
        return FileResponse(target, media_type="text/plain")

    def owner(request, response=None):
        token = request.cookies.get("commerce_chat")
        if not token and response is not None:
            token = secrets.token_urlsafe(32)
            response.set_cookie("commerce_chat", token, httponly=True, samesite="strict",
                                max_age=365 * 86400, secure=request.url.scheme == "https")
        return sha256((token or "").encode()).hexdigest()

    @api.get("/api/sources")
    def list_sources(request: Request):
        return {"items": sources.get(store, owner(request))}

    @api.get("/api/source-profiles")
    def profiles():
        return [{"name": name, "kind": cfg["kind"]} for name, cfg in connectors.profiles().items()]

    @api.post("/api/sources", status_code=201)
    def upload(request: Request, response: Response, file: UploadFile, name: str = Query("", max_length=100)):
        filename = file.filename or ""
        snapshot = sources.import_file(filename, file.file.read(sources.MAX_BYTES + 1))
        return sources.save(store, owner(request, response), name or filename, *snapshot)

    @api.post("/api/sources/sync", status_code=201)
    def sync(request: Request, response: Response, profile: str = Query(min_length=1, max_length=100)):
        if request.headers.get("x-source-sync") != "1":
            raise HTTPException(400, "请在工作台发起同步。")
        return sources.save(store, owner(request, response), profile, *connectors.sync(profile))

    @api.delete("/api/sources/{source_id}", status_code=204)
    def forget(request: Request, source_id: str):
        with store.connect() as db:
            deleted = db.execute("DELETE FROM sources WHERE owner=? AND id=?", (owner(request), source_id))
            if not deleted.rowcount:
                raise HTTPException(404, "数据源不存在。")
        return Response(status_code=204)

    @api.post("/api/sessions", status_code=201)
    def new_session(request: Request, response: Response):
        return store.create(owner(request, response))

    @api.get("/api/sessions")
    def sessions(request: Request):
        return store.recent(owner(request))

    @api.get("/api/evaluations")
    def evaluations(request: Request):
        return {"archive": archive(), "offline": center.latest, "running": center.lock.locked(),
                "runtime": monitor.summary(owner(request))}

    @api.get("/api/evaluations/benchmark")
    def benchmark():
        path = app.ROOT / "reports/evaluation/benchmark/summary.json"
        if not path.is_file():
            raise HTTPException(404, "未找到评测归档。")
        return FileResponse(path, media_type="application/json", headers={"Cache-Control": "no-store"})

    @api.post("/api/evaluations/offline")
    def evaluate(request: Request):
        if request.headers.get("x-evaluate") != "offline":
            raise HTTPException(400, "请从评测中心启动离线回归。")
        result = center.run()
        if result is None:
            raise HTTPException(409, "已有离线评测正在运行，请稍后刷新。")
        return result

    def read(key, sid, history=False):
        state = store.read(key, sid, history)
        if state is None:
            raise HTTPException(404, "会话不存在或已删除")
        return state

    @api.get("/api/sessions/{sid}")
    def history(sid: str, request: Request):
        return read(owner(request), sid, True)

    @api.delete("/api/sessions/{sid}", status_code=204)
    def delete(sid: str, request: Request):
        if not store.delete(owner(request), sid):
            raise HTTPException(404, "会话不存在或已删除")
        monitor.forget(owner(request), sid)
        return Response(status_code=204)

    @observed("answer")
    def handle(body, request, preview=False, trace_id=None):
        key = owner(request)
        state = read(key, body.session_id) if body.session_id else None
        if not state and body.revision is not None:
            raise HTTPException(400, "revision 需要与 session_id 一起使用")
        if state and body.revision is not None and body.revision != state["revision"]:
            raise StaleTurn
        previous = state["context"] if state else {}
        current = previous.get("source_id")
        if state and state["revision"] and "source_id" in body.model_fields_set and body.source_id != current:
            raise HTTPException(409, "切换数据源请新建会话。")
        source_id = body.source_id or current
        if source_id:
            source = sources.get(store, key, source_id, with_data=True)
            if not source:
                raise HTTPException(404, "数据源不存在或已删除，请新建会话。")
            if preview:
                return {}
            table = body.table if "table" in body.model_fields_set else previous.get("table")
            turn, context = dynamic.respond(body.question, source, previous, table, body.use_model)
        else:
            if body.table or body.use_model:
                raise HTTPException(400, "请先选择外部数据源。")
            turn, context = dialogue.respond(body.question, previous, answer, preview=preview)
        if not preview:
            turn["trace_id"] = trace_id
            turn["charts"] = visuals.charts_for(turn)
        if preview or not state:
            return turn
        store.append(key, state, turn, context)
        return turn | {"session_id": state["id"], "revision": state["revision"] + 1, "context": context}

    @api.post("/api/preview")
    def preview(body: Question, request: Request):
        return handle(body, request, True)

    @api.post("/api/ask")
    def ask(body: Question, request: Request, response: Response):
        key = owner(request, response)
        result, code = {}, 500
        with collect() as trace:
            try:
                result = handle(body, request, trace_id=trace.id)
                code = 200
                return result
            except (StaleTurn, HTTPException, sources.SourceError) as exc:
                code = exc.status_code if isinstance(exc, HTTPException) else (409 if isinstance(exc, StaleTurn) else 400)
                raise
            finally:
                monitor.record(key, body.session_id, trace, result, code)

    return api
