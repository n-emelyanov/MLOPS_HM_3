from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from agent import run_agent
from db import close_pool, connect, init_pool
from memory_store import delete_memory, remember, update_memory
from settings import get_settings, load_agent_config
from tools import ToolError, create_ticket_from_proposal


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_pool()
    yield
    close_pool()


app = FastAPI(title="NimbusDesk support agent", version="1.0.0", lifespan=lifespan)


def auth_user(authorization: str | None) -> dict[str, str]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Bearer token required")
    token = authorization.split(" ", 1)[1].strip()
    user = get_settings().token_map().get(token)
    if not user:
        raise HTTPException(401, "unknown token")
    return user


class ChatIn(BaseModel):
    text: str = Field(min_length=1)
    dialog_id: str | None = None
    idempotency_key: str | None = None
    config: str | None = None


class MemoryIn(BaseModel):
    memory_key: str
    value: str | None = None
    op: str = "remember"  # remember|update|delete


class ConfirmIn(BaseModel):
    proposal_id: str
    dialog_id: str
    idempotency_key: str = Field(min_length=1)


@app.get("/health")
def health() -> dict[str, Any]:
    settings = get_settings()
    checks: dict[str, Any] = {"app": "ok"}
    try:
        with connect() as conn:
            conn.execute("SELECT 1")
        checks["postgres"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["postgres"] = f"error: {exc}"
    try:
        r = httpx.get(f"{settings.domain_api_url.rstrip('/')}/health", timeout=5.0)
        checks["domain_api"] = "ok" if r.status_code == 200 else f"http_{r.status_code}"
    except Exception as exc:  # noqa: BLE001
        checks["domain_api"] = f"error: {exc}"
    checks["llm"] = "configured" if not settings.mock_mode() else "mock"
    checks["config"] = load_agent_config()["name"]
    ok = checks["postgres"] == "ok" and checks["domain_api"] == "ok"
    return {"status": "ok" if ok else "degraded", "checks": checks}


@app.post("/v1/seed")
def seed_endpoint() -> dict:
    from seed import seed

    return seed()


@app.post("/v1/chat")
def chat(body: ChatIn, authorization: str | None = Header(default=None)) -> EventSourceResponse:
    user = auth_user(authorization)
    dialog_id = body.dialog_id or f"dlg_{uuid.uuid4().hex[:10]}"

    def gen():
        for item in run_agent(
            user=user,
            dialog_id=dialog_id,
            text=body.text,
            config_name=body.config,
            idempotency_key=body.idempotency_key,
        ):
            yield {"event": item["event"], "data": json.dumps(item["data"], ensure_ascii=False)}

    return EventSourceResponse(gen())


@app.post("/v1/chat/sync")
def chat_sync(body: ChatIn, authorization: str | None = Header(default=None)) -> dict:
    """Non-streaming helper for eval/tests."""
    user = auth_user(authorization)
    dialog_id = body.dialog_id or f"dlg_{uuid.uuid4().hex[:10]}"
    final = None
    event_names: list[str] = []
    tool_events: list[dict[str, Any]] = []
    for item in run_agent(
        user=user,
        dialog_id=dialog_id,
        text=body.text,
        config_name=body.config,
        idempotency_key=body.idempotency_key,
    ):
        event_names.append(item["event"])
        if item["event"] in {"tool_start", "tool_result", "error"}:
            tool_events.append({"event": item["event"], "data": item["data"]})
        if item["event"] == "done":
            final = dict(item["data"])
    if not final:
        raise HTTPException(500, "no done event")
    final["dialog_id"] = dialog_id
    final["event_names"] = event_names
    final["tool_events"] = tool_events
    return final


@app.post("/v1/memory")
def memory_api(body: MemoryIn, authorization: str | None = Header(default=None)) -> dict:
    user = auth_user(authorization)
    if body.op == "delete":
        return delete_memory(user, body.memory_key)
    if body.value is None:
        raise HTTPException(400, "value required")
    if body.op == "update":
        return update_memory(user, body.memory_key, body.value)
    return remember(user, body.memory_key, body.value)


@app.post("/v1/confirm")
def confirm(body: ConfirmIn, authorization: str | None = Header(default=None)) -> dict:
    user = auth_user(authorization)
    try:
        result = create_ticket_from_proposal(user, body.proposal_id, body.idempotency_key)
    except ToolError as exc:
        raise HTTPException(400 if exc.code != "forbidden" else 403, str(exc)) from exc
    return result


@app.get("/v1/proposals/latest")
def latest_proposal(dialog_id: str, authorization: str | None = Header(default=None)) -> dict:
    user = auth_user(authorization)
    with connect() as conn:
        row = conn.execute(
            """
            SELECT proposal_id, payload, status, created_at
            FROM proposals
            WHERE dialog_id=%s AND user_id=%s
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (dialog_id, user["user_id"]),
        ).fetchone()
    if not row:
        raise HTTPException(404, "no proposal")
    return dict(row)


@app.get("/v1/traces/{trace_id}")
def get_trace(trace_id: str) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT * FROM traces WHERE trace_id=%s", (trace_id,)).fetchone()
    if not row:
        raise HTTPException(404, "trace not found")
    return dict(row)


@app.get("/traces", response_class=HTMLResponse)
def traces_page() -> str:
    with connect() as conn:
        rows = conn.execute(
            "SELECT trace_id, request_id, created_at FROM traces ORDER BY created_at DESC LIMIT 50"
        ).fetchall()
    items = "".join(
        f"<li><a href='/v1/traces/{r['trace_id']}'>{r['trace_id']}</a> · {r['request_id']} · {r['created_at']}</li>"
        for r in rows
    )
    return f"<html><body><h1>NimbusDesk traces</h1><ul>{items or '<li>empty</li>'}</ul></body></html>"


@app.get("/")
def root() -> HTMLResponse:
    return HTMLResponse(
        """
        <html><body>
        <h1>NimbusDesk agent</h1>
        <p>POST /v1/chat (SSE), POST /v1/chat/sync, POST /v1/memory, POST /v1/confirm, GET /traces</p>
        <p>Auth: Bearer token from .env (TOKEN_ALICE / ...)</p>
        </body></html>
        """
    )


@app.exception_handler(PermissionError)
async def permission_handler(_, exc: PermissionError):
    return JSONResponse({"error": str(exc)}, status_code=403)
