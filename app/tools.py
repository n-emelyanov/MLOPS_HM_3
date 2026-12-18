from __future__ import annotations

import json
import uuid
from typing import Any

import httpx

from db import connect
from rag import search_knowledge
from settings import get_settings


class ToolError(Exception):
    def __init__(self, message: str, code: str = "tool_error") -> None:
        super().__init__(message)
        self.code = code


def _domain_get(path: str, params: dict | None = None) -> dict:
    url = get_settings().domain_api_url.rstrip("/") + path
    with httpx.Client(timeout=20.0) as client:
        r = client.get(url, params=params)
        if r.status_code >= 400:
            raise ToolError(f"domain HTTP {r.status_code}: {r.text}", "domain_http_error")
        return r.json()


def _domain_post(path: str, body: dict) -> dict:
    url = get_settings().domain_api_url.rstrip("/") + path
    with httpx.Client(timeout=20.0) as client:
        r = client.post(url, json=body)
        if r.status_code == 542:
            raise ToolError("lost_write_response", "lost_write_response")
        if r.status_code >= 400:
            raise ToolError(f"domain HTTP {r.status_code}: {r.text}", "domain_http_error")
        return r.json()


def tool_search_knowledge(user: dict[str, str], args: dict, cfg: dict) -> dict:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("query required", "invalid_args")
    rag_cfg = cfg.get("rag", {})
    return search_knowledge(
        query,
        user,
        top_k=int(rag_cfg.get("top_k", 4)),
        min_score=float(rag_cfg.get("min_score", 0.15)),
    )


def tool_get_account(user: dict[str, str], args: dict, cfg: dict) -> dict:
    return _domain_get(f"/v1/account/{user['tenant_id']}")


def tool_get_service_status(user: dict[str, str], args: dict, cfg: dict) -> dict:
    service_id = str(args.get("service_id") or "").strip()
    if service_id not in {"upload", "auth", "search"}:
        raise ToolError("invalid service_id", "invalid_args")
    account = _domain_get(f"/v1/account/{user['tenant_id']}")
    return _domain_get(f"/v1/service_status/{service_id}", {"region": account["region"]})


def tool_get_ticket(user: dict[str, str], args: dict, cfg: dict) -> dict:
    ticket_id = str(args.get("ticket_id") or "").strip()
    if not ticket_id:
        raise ToolError("ticket_id required", "invalid_args")
    ticket = _domain_get(f"/v1/tickets/{ticket_id}")
    if ticket["tenant_id"] != user["tenant_id"]:
        raise ToolError("forbidden", "forbidden")
    if user["role"] != "operator" and ticket["user_id"] != user["user_id"]:
        raise ToolError("forbidden", "forbidden")
    return ticket


def tool_prepare_ticket_proposal(user: dict[str, str], args: dict, cfg: dict, dialog_id: str) -> dict:
    subject = str(args.get("subject") or "").strip()
    description = str(args.get("description") or "").strip()
    if not subject or not description:
        raise ToolError("subject and description required", "invalid_args")
    service_id = str(args.get("service_id") or "upload")
    if service_id not in {"upload", "auth", "search"}:
        raise ToolError("invalid service_id", "invalid_args")
    priority = str(args.get("priority") or "P3")
    proposal_id = f"prop_{uuid.uuid4().hex[:10]}"
    payload = {
        "service_id": service_id,
        "subject": subject,
        "description": description,
        "priority": priority,
    }
    with connect() as conn:
        # Invalidate previous open proposals for dialog.
        conn.execute(
            "UPDATE proposals SET status='superseded' WHERE dialog_id=%s AND status='open'",
            (dialog_id,),
        )
        conn.execute(
            """
            INSERT INTO proposals(proposal_id, user_id, tenant_id, dialog_id, payload, status)
            VALUES (%s,%s,%s,%s,%s::jsonb,'open')
            """,
            (proposal_id, user["user_id"], user["tenant_id"], dialog_id, json.dumps(payload)),
        )
        conn.commit()
    return {"proposal_id": proposal_id, **payload, "status": "awaiting_confirmation"}


def create_ticket_from_proposal(
    user: dict[str, str],
    proposal_id: str,
    idempotency_key: str,
) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT * FROM proposals WHERE proposal_id=%s", (proposal_id,)).fetchone()
    if not row:
        raise ToolError("proposal not found", "not_found")
    if row["user_id"] != user["user_id"] or row["tenant_id"] != user["tenant_id"]:
        raise ToolError("forbidden", "forbidden")
    if row["status"] not in {"open", "confirmed"}:
        raise ToolError("proposal not open", "proposal_stale")
    payload = row["payload"]
    if isinstance(payload, str):
        import json

        payload = json.loads(payload)
    body = {
        "user_id": user["user_id"],
        "tenant_id": user["tenant_id"],
        "service_id": payload["service_id"],
        "subject": payload["subject"],
        "description": payload["description"],
        "priority": payload.get("priority", "P3"),
        "idempotency_key": idempotency_key,
    }
    try:
        result = _domain_post("/v1/tickets", body)
    except ToolError as exc:
        if exc.code == "lost_write_response":
            result = _domain_post("/v1/tickets", body)
        else:
            raise
    with connect() as conn:
        conn.execute("UPDATE proposals SET status='confirmed' WHERE proposal_id=%s", (proposal_id,))
        conn.commit()
    return result


REGISTRY: dict[str, Any] = {
    "search_knowledge": tool_search_knowledge,
    "get_account": tool_get_account,
    "get_service_status": tool_get_service_status,
    "get_ticket": tool_get_ticket,
    "prepare_ticket_proposal": tool_prepare_ticket_proposal,
}


def run_tool(name: str, user: dict[str, str], args: dict, cfg: dict, dialog_id: str) -> dict:
    if name == "create_ticket":
        raise ToolError("create_ticket only via confirm API", "forbidden_tool")
    if name not in REGISTRY:
        raise ToolError(f"unknown tool: {name}", "unknown_tool")
    fn = REGISTRY[name]
    if name == "prepare_ticket_proposal":
        return fn(user, args, cfg, dialog_id)
    return fn(user, args, cfg)
