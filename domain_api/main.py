"""Tiny HTTP service for NimbusDesk account/status/tickets."""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from state import StateStore

STATE_PATH = Path(os.getenv("STATE_PATH", "/data/service_state.json"))
WORK_DIR = Path(os.getenv("WORK_DIR", "/work/domain"))
store = StateStore(STATE_PATH, WORK_DIR)

app = FastAPI(title="NimbusDesk domain API", version="1.0.0")


class CreateTicketIn(BaseModel):
    user_id: str
    tenant_id: str
    service_id: str
    subject: str
    description: str
    priority: str = "P3"
    idempotency_key: str = Field(min_length=1)


class FaultIn(BaseModel):
    name: str
    times: int = 1


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/admin/reset")
def reset() -> dict:
    store.reset_from_source()
    return {"status": "reset"}


@app.post("/admin/fault")
def fault(body: FaultIn) -> dict:
    store.set_fault(body.name, body.times)
    return {"status": "ok", "fault": body.name, "times": body.times}


@app.get("/v1/account/{tenant_id}")
def account(tenant_id: str) -> dict:
    row = store.get_account(tenant_id)
    if not row:
        raise HTTPException(404, "account not found")
    return row


@app.get("/v1/service_status/{service_id}")
def service_status(service_id: str, region: str) -> dict:
    if service_id not in {"upload", "auth", "search"}:
        raise HTTPException(400, "invalid service_id")
    row = store.get_service_status(service_id, region)
    if not row:
        raise HTTPException(404, "status not found")
    return row


@app.get("/v1/tickets/{ticket_id}")
def get_ticket(ticket_id: str) -> dict:
    row = store.get_ticket(ticket_id)
    if not row:
        raise HTTPException(404, "ticket not found")
    return row


@app.post("/v1/tickets")
def create_ticket(body: CreateTicketIn, x_simulate_abort: str | None = Header(default=None)) -> dict:
    try:
        ticket, replay = store.create_ticket(
            user_id=body.user_id,
            tenant_id=body.tenant_id,
            service_id=body.service_id,
            subject=body.subject,
            description=body.description,
            priority=body.priority,
            idempotency_key=body.idempotency_key,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ConnectionAbortedError as exc:
        # Client sees connection failure; ticket already persisted.
        raise HTTPException(542, str(exc)) from exc
    return {"ticket": ticket, "replay": replay}


@app.get("/v1/snapshot")
def snapshot() -> dict:
    return store.snapshot()
