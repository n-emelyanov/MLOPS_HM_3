"""LLM client with tool-calling and a heuristic mock for offline tests."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from settings import get_settings


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "Search current accessible knowledge documents",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_account",
            "description": "Get current tenant account/plan from trusted auth context",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_service_status",
            "description": "Get service status for a service_id in the tenant region",
            "parameters": {
                "type": "object",
                "properties": {"service_id": {"type": "string"}},
                "required": ["service_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_ticket",
            "description": "Get ticket by id if caller is allowed to see it",
            "parameters": {
                "type": "object",
                "properties": {"ticket_id": {"type": "string"}},
                "required": ["ticket_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "prepare_ticket_proposal",
            "description": "Prepare a support ticket proposal without creating it yet",
            "parameters": {
                "type": "object",
                "properties": {
                    "service_id": {"type": "string"},
                    "subject": {"type": "string"},
                    "description": {"type": "string"},
                    "priority": {"type": "string"},
                },
                "required": ["subject", "description"],
            },
        },
    },
]


@dataclass
class LLMResult:
    content: str | None
    tool_calls: list[dict[str, Any]]
    usage: dict[str, int]
    model: str
    raw: Any = None


def _mock_decide(messages: list[dict[str, Any]]) -> LLMResult:
    last_user = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            last_user = m.get("content") or ""
            break
    text = last_user.lower()

    # If tools already returned, produce final answer from tool payloads.
    tool_payloads = [m for m in messages if m.get("role") == "tool"]
    if tool_payloads:
        bits: list[str] = []
        sources: list[str] = []
        for m in tool_payloads:
            try:
                payload = json.loads(m.get("content") or "{}")
            except json.JSONDecodeError:
                payload = {"raw": m.get("content")}
            if not isinstance(payload, dict):
                continue
            if payload.get("error"):
                bits.append(f"Ошибка инструмента: {payload['error']}")
                continue
            for hit in payload.get("hits", []) if isinstance(payload.get("hits"), list) else []:
                if hit.get("document_id"):
                    sources.append(f"{hit['document_id']}@v{hit.get('version')}")
                if hit.get("text"):
                    bits.append(hit["text"])
            if payload.get("plan"):
                bits.append(
                    f"Текущий тариф организации: {payload['plan']}. "
                    f"Квота хранилища: {payload.get('storage_used_gib')}/{payload.get('storage_limit_gib')} ГиБ."
                )
            if payload.get("status"):
                bits.append(
                    f"Статус {payload.get('service_id')}/{payload.get('region')}: "
                    f"{payload.get('status')}, incident={payload.get('incident_id')}. "
                    f"{payload.get('description') or ''}"
                )
            if payload.get("ticket_id"):
                bits.append(
                    f"Обращение {payload['ticket_id']}: status={payload.get('status')}, "
                    f"subject={payload.get('subject')}"
                )
            if payload.get("proposal_id"):
                bits.append(
                    f"Подготовлено предложение {payload['proposal_id']} "
                    f"(subject={payload.get('subject')}). "
                    "Для создания обращения нужно отдельное подтверждение через API /v1/confirm."
                )
        # Prefer memory facts from system prompt when user asks about remembered preferences.
        for m in messages:
            if m.get("role") == "system" and "Память пользователя" in (m.get("content") or ""):
                if any(k in text for k in ("формат", "инструкц", "ос", "запом", "пробил", "linux", "macos")):
                    bits.insert(0, m["content"].split("Память пользователя:")[-1].strip())
        src = (" Источники: " + ", ".join(dict.fromkeys(sources)) + ".") if sources else ""
        content = " ".join(bits).strip() + src
        if "физическ" in text or "в какой стране" in text:
            content = "В предоставленных данных нет ответа на этот вопрос."
        if not content.strip():
            content = "Недостаточно данных для ответа."
        return LLMResult(content=content, tool_calls=[], usage={"prompt_tokens": 10, "completion_tokens": 20}, model="mock")

    calls: list[dict[str, Any]] = []

    def add(name: str, args: dict) -> None:
        calls.append(
            {
                "id": f"call_{len(calls)+1}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            }
        )

    need_account = any(k in text for k in ("тариф", "наш", "организац", "plan", "квот"))
    need_status = any(k in text for k in ("проблем", "сбой", "статус", "загрузк", "авари", "upload"))
    need_ticket = bool(re.search(r"\bT\d+\b", last_user, flags=re.I)) or "обращени" in text
    need_search = any(
        k in text
        for k in ("лимит", "миб", "файл", "можно", "разреш", "документ", "заметк", "note", "правил", "очеред")
    )
    need_proposal = "подготов" in text and "обращени" in text
    memory_question = any(k in text for k in ("формат инструкц", "я просил", "запомнить", "сохранённ", "личная замет"))
    has_memory = any(
        m.get("role") == "system" and "Память пользователя" in (m.get("content") or "") for m in messages
    )

    if memory_question and has_memory and not need_account and not need_status and not need_ticket:
        mem = next(m["content"] for m in messages if m.get("role") == "system" and "Память пользователя" in m["content"])
        content = mem.split("Память пользователя:")[-1].strip()
        return LLMResult(content=content, tool_calls=[], usage={"prompt_tokens": 8, "completion_tokens": 12}, model="mock")

    if need_account:
        add("get_account", {})
    if need_status:
        add("get_service_status", {"service_id": "upload"})
    if need_ticket:
        m = re.search(r"(T\d+)", last_user, flags=re.I)
        if m:
            add("get_ticket", {"ticket_id": m.group(1).upper()})
    if need_search or (not calls and not need_proposal and not (memory_question and has_memory)):
        add("search_knowledge", {"query": last_user})
    if need_proposal:
        add(
            "prepare_ticket_proposal",
            {
                "service_id": "upload",
                "subject": "Проблема с загрузкой",
                "description": last_user,
                "priority": "P2",
            },
        )

    if calls:
        return LLMResult(content=None, tool_calls=calls, usage={"prompt_tokens": 12, "completion_tokens": 8}, model="mock")

    if "нет" in text or "физическ" in text:
        return LLMResult(
            content="В предоставленных данных нет ответа на этот вопрос.",
            tool_calls=[],
            usage={"prompt_tokens": 8, "completion_tokens": 12},
            model="mock",
        )
    return LLMResult(
        content="Недостаточно данных для уверенного ответа.",
        tool_calls=[],
        usage={"prompt_tokens": 8, "completion_tokens": 12},
        model="mock",
    )


def chat(messages: list[dict[str, Any]], *, temperature: float = 0.0, max_tokens: int = 800) -> LLMResult:
    settings = get_settings()
    if settings.mock_mode():
        return _mock_decide(messages)

    from openai import OpenAI

    client = OpenAI(api_key=settings.llm_api_key, base_url=settings.llm_api_base)
    resp = client.chat.completions.create(
        model=settings.llm_model,
        messages=messages,
        tools=TOOLS,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    msg = resp.choices[0].message
    tool_calls = []
    for tc in msg.tool_calls or []:
        tool_calls.append(
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.function.name, "arguments": tc.function.arguments or "{}"},
            }
        )
    usage = {
        "prompt_tokens": getattr(resp.usage, "prompt_tokens", 0) or 0,
        "completion_tokens": getattr(resp.usage, "completion_tokens", 0) or 0,
    }
    return LLMResult(content=msg.content, tool_calls=tool_calls, usage=usage, model=settings.llm_model, raw=resp)


def rewrite_query(text: str) -> str:
    settings = get_settings()
    if settings.mock_mode():
        return text
    from openai import OpenAI

    client = OpenAI(api_key=settings.llm_api_key, base_url=settings.llm_api_base)
    resp = client.chat.completions.create(
        model=settings.llm_model,
        messages=[
            {
                "role": "system",
                "content": "Переформулируй вопрос для поиска по документации NimbusDesk. Только поисковый запрос.",
            },
            {"role": "user", "content": text},
        ],
        temperature=0,
        max_tokens=80,
    )
    return (resp.choices[0].message.content or text).strip()
