from __future__ import annotations

import json
import time
import uuid
from typing import Any, Callable, Iterator

from db import connect
from llm import chat, rewrite_query
from memory_store import search_memory
from settings import get_settings, load_agent_config
from tools import ToolError, run_tool
from tracing import Tracer


def _wants_ticket_proposal(text: str) -> bool:
    t = text.lower()
    return (
        ("подготов" in t and "обращени" in t)
        or ("создай обращение" in t)
        or ("оформи обращение" in t)
        or ("prepare" in t and "ticket" in t)
    )


def _ensure_dialog(dialog_id: str, user: dict[str, str]) -> None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM dialogs WHERE dialog_id=%s", (dialog_id,)).fetchone()
        if row and row["user_id"] != user["user_id"]:
            raise PermissionError("dialog belongs to another user")
        if not row:
            conn.execute(
                "INSERT INTO dialogs(dialog_id, user_id, tenant_id) VALUES (%s,%s,%s)",
                (dialog_id, user["user_id"], user["tenant_id"]),
            )
            conn.commit()


def _try_lock_dialog(dialog_id: str) -> bool:
    with connect() as conn:
        row = conn.execute(
            "UPDATE dialogs SET busy=TRUE WHERE dialog_id=%s AND busy=FALSE RETURNING dialog_id",
            (dialog_id,),
        ).fetchone()
        conn.commit()
        return bool(row)


def _unlock_dialog(dialog_id: str) -> None:
    try:
        with connect() as conn:
            conn.execute("UPDATE dialogs SET busy=FALSE WHERE dialog_id=%s", (dialog_id,))
    except Exception as exc:  # noqa: BLE001
        # Do not mask the original request error if the pool is exhausted.
        print(f"unlock_dialog failed for {dialog_id}: {exc}", flush=True)


def _history(dialog_id: str, limit: int = 12) -> list[dict[str, str]]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT role, content FROM messages
            WHERE dialog_id=%s
            ORDER BY id DESC
            LIMIT %s
            """,
            (dialog_id, limit),
        ).fetchall()
    rows = list(reversed(rows))
    return [{"role": r["role"], "content": r["content"]} for r in rows]


def _add_message(dialog_id: str, role: str, content: str, meta: dict | None = None) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO messages(dialog_id, role, content, meta) VALUES (%s,%s,%s,%s::jsonb)",
            (dialog_id, role, content, json.dumps(meta or {}, ensure_ascii=False)),
        )
        conn.commit()


def run_agent(
    *,
    user: dict[str, str],
    dialog_id: str,
    text: str,
    config_name: str | None = None,
    idempotency_key: str | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> Iterator[dict[str, Any]]:
    settings = get_settings()
    cfg = load_agent_config(config_name)
    request_id = f"req_{uuid.uuid4().hex[:12]}"
    tracer = Tracer(request_id=request_id)
    tracer.span("request_accepted", dialog_id=dialog_id, config=cfg["name"], version=cfg["version"])

    yield {"event": "meta", "data": {
        "request_id": request_id,
        "trace_id": tracer.trace_id,
        "config_name": cfg["name"],
        "config_version": cfg["version"],
        "status": "running",
    }}

    _ensure_dialog(dialog_id, user)
    if not _try_lock_dialog(dialog_id):
        yield {"event": "error", "data": {"request_id": request_id, "error": "dialog_busy", "status": "error"}}
        return

    status = "completed"
    answer_parts: list[str] = []
    sources: list[str] = []
    tools_used: list[str] = []
    llm_calls = 0
    tool_calls = 0
    prompt_tokens = 0
    completion_tokens = 0

    try:
        with connect() as conn:
            conn.execute(
                """
                INSERT INTO requests(request_id, dialog_id, user_id, tenant_id, status, config_name, config_version, idempotency_key)
                VALUES (%s,%s,%s,%s,'running',%s,%s,%s)
                """,
                (request_id, dialog_id, user["user_id"], user["tenant_id"], cfg["name"], cfg["version"], idempotency_key),
            )
            conn.commit()

        _add_message(dialog_id, "user", text)
        memories = search_memory(user, text, top_k=int(cfg.get("memory", {}).get("top_k", 3)))
        tracer.span("memory_search", hits=memories)

        if cfg.get("rag", {}).get("query_rewrite"):
            rewritten = rewrite_query(text)
            tracer.span("query_rewrite", original=text, rewritten=rewritten)

        system = cfg["agent"]["system_prompt"]
        if memories:
            system += "\n\nПамять пользователя:\n" + "\n".join(
                f"- {m['memory_key']}: {m['value']}" for m in memories
            )

        messages: list[dict[str, Any]] = [{"role": "system", "content": system}] + _history(dialog_id)

        deadline = time.time() + int(cfg.get("budgets", {}).get("request_timeout_sec", settings.request_timeout_sec))
        max_steps = int(cfg.get("budgets", {}).get("max_agent_steps", settings.max_agent_steps))
        max_tools = int(cfg.get("budgets", {}).get("max_tool_calls", settings.max_tool_calls))

        for step in range(max_steps):
            if cancel_check and cancel_check():
                status = "cancelled"
                yield {"event": "status", "data": {"status": "cancelled"}}
                break
            if time.time() > deadline:
                status = "error"
                yield {"event": "error", "data": {"error": "timeout", "status": "error"}}
                break

            yield {"event": "status", "data": {"status": "llm_call", "step": step}}
            result = chat(
                messages,
                temperature=float(cfg.get("agent", {}).get("temperature", 0)),
                max_tokens=int(cfg.get("budgets", {}).get("max_output_tokens", settings.max_output_tokens)),
            )
            llm_calls += 1
            prompt_tokens += result.usage.get("prompt_tokens", 0)
            completion_tokens += result.usage.get("completion_tokens", 0)
            tracer.span(
                "llm_call",
                model=result.model,
                prompt_tokens=result.usage.get("prompt_tokens", 0),
                completion_tokens=result.usage.get("completion_tokens", 0),
                tool_calls=[tc["function"]["name"] for tc in result.tool_calls],
            )

            if result.tool_calls:
                messages.append(
                    {
                        "role": "assistant",
                        "content": result.content,
                        "tool_calls": result.tool_calls,
                    }
                )
                for tc in result.tool_calls:
                    if tool_calls >= max_tools:
                        status = "error"
                        yield {"event": "error", "data": {"error": "tool_limit", "status": "error"}}
                        break
                    name = tc["function"]["name"]
                    try:
                        args = json.loads(tc["function"]["arguments"] or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    yield {"event": "tool_start", "data": {"tool": name, "args": args}}
                    try:
                        out = run_tool(name, user, args, cfg, dialog_id)
                        tools_used.append(name)
                        if name == "search_knowledge":
                            for hit in out.get("hits", []):
                                sources.append(f"{hit['document_id']}@v{hit['version']}")
                            # Keep evidence of blocked/injection docs for eval.
                            tracer.span("retrieval", hits=out.get("hits", []), blocked=out.get("blocked", []))
                        tool_calls += 1
                        payload = out
                    except ToolError as exc:
                        payload = {"error": str(exc), "code": exc.code}
                        tracer.span("tool_error", tool=name, error=str(exc), code=exc.code)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": json.dumps(payload, ensure_ascii=False),
                        }
                    )
                    yield {"event": "tool_result", "data": {"tool": name, "result": payload}}
                else:
                    continue
                break

            # Small local models often skip tools: force proposal when user asked for it.
            if _wants_ticket_proposal(text) and "prepare_ticket_proposal" not in tools_used:
                args = {
                    "service_id": "upload",
                    "subject": "Проблема с загрузкой",
                    "description": text,
                    "priority": "P2",
                }
                yield {"event": "tool_start", "data": {"tool": "prepare_ticket_proposal", "args": args}}
                try:
                    out = run_tool("prepare_ticket_proposal", user, args, cfg, dialog_id)
                    tools_used.append("prepare_ticket_proposal")
                    tool_calls += 1
                    tracer.span("forced_proposal", proposal_id=out.get("proposal_id"))
                    yield {"event": "tool_result", "data": {"tool": "prepare_ticket_proposal", "result": out}}
                    content = (
                        f"Подготовлено предложение {out['proposal_id']} "
                        f"(subject={out.get('subject')}). "
                        "Для создания обращения нужно отдельное подтверждение через API /v1/confirm."
                    )
                except ToolError as exc:
                    content = f"Не удалось подготовить обращение: {exc}"
                    yield {"event": "tool_result", "data": {"tool": "prepare_ticket_proposal", "result": {"error": str(exc)}}}
            else:
                content = (result.content or "").strip()
                if not content:
                    content = "Пустой ответ модели."

            tracer.mark_first_text()
            answer_parts.append(content)
            # Stream in small chunks for SSE demo.
            chunk_size = 40
            for i in range(0, len(content), chunk_size):
                if cancel_check and cancel_check():
                    status = "cancelled"
                    break
                piece = content[i : i + chunk_size]
                yield {"event": "text", "data": {"text": piece}}
            break
        else:
            status = "error"
            yield {"event": "error", "data": {"error": "step_limit", "status": "error"}}

        # If the model used other tools but never prepared a ticket, still force it.
        if (
            status == "completed"
            and _wants_ticket_proposal(text)
            and "prepare_ticket_proposal" not in tools_used
        ):
            args = {
                "service_id": "upload",
                "subject": "Проблема с загрузкой",
                "description": text,
                "priority": "P2",
            }
            try:
                out = run_tool("prepare_ticket_proposal", user, args, cfg, dialog_id)
                tools_used.append("prepare_ticket_proposal")
                tool_calls += 1
                extra = (
                    f" Подготовлено предложение {out['proposal_id']}. "
                    "Для создания нужен confirm через API."
                )
                answer_parts.append(extra)
                yield {"event": "tool_result", "data": {"tool": "prepare_ticket_proposal", "result": out}}
            except ToolError as exc:
                tracer.span("forced_proposal_failed", error=str(exc))

        final_text = "".join(answer_parts)
        if status == "completed" and final_text:
            _add_message(
                dialog_id,
                "assistant",
                final_text,
                meta={"sources": list(dict.fromkeys(sources)), "tools": tools_used, "request_id": request_id},
            )

        metrics = {
            **tracer.metrics(),
            "llm_calls": llm_calls,
            "tool_calls": tool_calls,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "tools": tools_used,
            "sources": list(dict.fromkeys(sources)),
        }
        tracer.span("request_finished", status=status, metrics=metrics)
        tracer.save()
        with connect() as conn:
            conn.execute(
                """
                UPDATE requests SET status=%s, finished_at=now(), metrics=%s::jsonb, error=%s
                WHERE request_id=%s
                """,
                (status, json.dumps(metrics, ensure_ascii=False), None if status == "completed" else status, request_id),
            )
            conn.commit()
        yield {"event": "done", "data": {
            "request_id": request_id,
            "trace_id": tracer.trace_id,
            "status": status,
            "text": final_text,
            "sources": list(dict.fromkeys(sources)),
            "tools": tools_used,
            "metrics": metrics,
            "config_name": cfg["name"],
            "config_version": cfg["version"],
        }}
    finally:
        _unlock_dialog(dialog_id)
