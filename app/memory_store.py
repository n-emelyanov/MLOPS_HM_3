from __future__ import annotations

import uuid
from typing import Any

from db import connect
from embeddings import embed_query, embed_texts


def _latest_row(conn, user_id: str, memory_key: str) -> dict | None:
    return conn.execute(
        """
        SELECT * FROM memory_facts
        WHERE user_id = %s AND memory_key = %s
        ORDER BY version DESC
        LIMIT 1
        """,
        (user_id, memory_key),
    ).fetchone()


def remember(user: dict[str, str], memory_key: str, value: str) -> dict[str, Any]:
    vec = embed_texts([f"{memory_key}: {value}"])[0]
    with connect() as conn:
        with conn.transaction():
            prev = _latest_row(conn, user["user_id"], memory_key)
            version = (prev["version"] + 1) if prev else 1
            memory_id = f"mem_{uuid.uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO memory_facts(memory_id, user_id, tenant_id, memory_key, value, version, deleted, embedding)
                VALUES (%s,%s,%s,%s,%s,%s,FALSE,%s)
                """,
                (memory_id, user["user_id"], user["tenant_id"], memory_key, value, version, vec),
            )
    return {"memory_id": memory_id, "memory_key": memory_key, "value": value, "version": version}


def update_memory(user: dict[str, str], memory_key: str, value: str) -> dict[str, Any]:
    return remember(user, memory_key, value)


def delete_memory(user: dict[str, str], memory_key: str) -> dict[str, Any]:
    with connect() as conn:
        with conn.transaction():
            prev = _latest_row(conn, user["user_id"], memory_key)
            if not prev:
                return {"deleted": False, "reason": "not_found"}
            memory_id = f"mem_{uuid.uuid4().hex[:12]}"
            version = prev["version"] + 1
            conn.execute(
                """
                INSERT INTO memory_facts(memory_id, user_id, tenant_id, memory_key, value, version, deleted, embedding)
                VALUES (%s,%s,%s,%s,%s,%s,TRUE,%s)
                """,
                (memory_id, user["user_id"], user["tenant_id"], memory_key, prev["value"], version, prev["embedding"]),
            )
    return {"deleted": True, "memory_key": memory_key, "version": version}


def search_memory(user: dict[str, str], query: str, *, top_k: int = 3, min_score: float = 0.2) -> list[dict[str, Any]]:
    """Vector candidates + lexical fallback; authenticity from latest non-deleted row."""
    qvec = embed_query(query)
    qlow = query.lower()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT memory_id, user_id, memory_key, value, version, deleted,
                   1 - (embedding <=> %s::vector) AS score
            FROM memory_facts
            WHERE user_id = %s
            ORDER BY embedding <=> %s::vector
            LIMIT %s
            """,
            (qvec, user["user_id"], qvec, top_k * 8),
        ).fetchall()

        # Always also look at latest facts for lexical overlap / preference questions.
        latest_rows = conn.execute(
            """
            SELECT DISTINCT ON (memory_key) *
            FROM memory_facts
            WHERE user_id = %s
            ORDER BY memory_key, version DESC
            """,
            (user["user_id"],),
        ).fetchall()

        out: list[dict[str, Any]] = []
        seen_keys: set[str] = set()

        def add(latest: dict, score: float) -> None:
            key = latest["memory_key"]
            if key in seen_keys or latest["deleted"]:
                return
            seen_keys.add(key)
            out.append(
                {
                    "memory_id": latest["memory_id"],
                    "memory_key": latest["memory_key"],
                    "value": latest["value"],
                    "version": latest["version"],
                    "score": score,
                }
            )

        for row in rows:
            latest = _latest_row(conn, user["user_id"], row["memory_key"])
            if not latest or latest["deleted"]:
                continue
            score = float(row["score"])
            lexical = latest["memory_key"].lower() in qlow or latest["value"].lower() in qlow
            if score >= min_score or lexical:
                add(latest, score)
            if len(out) >= top_k:
                return out

        pref_ask = any(k in qlow for k in ("формат", "инструкц", "запом", "памят", "ос", "пробил", "каком"))
        for latest in latest_rows:
            if latest["deleted"]:
                continue
            lexical = latest["memory_key"].lower() in qlow or any(
                tok and tok in latest["value"].lower() for tok in qlow.split() if len(tok) > 3
            )
            if pref_ask or lexical:
                add(latest, 0.0)
            if len(out) >= top_k:
                break
    return out
