from __future__ import annotations

import json
import uuid
from typing import Any

from embeddings import embed_query, embed_texts
from db import connect


def chunk_text(text: str, size: int = 500, overlap: int = 50) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= size:
        return [text]
    chunks = []
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        chunks.append(text[start:end])
        if end == len(text):
            break
        start = max(end - overlap, start + 1)
    return chunks


def index_documents(docs: list[dict[str, Any]], *, chunk_size: int = 500, chunk_overlap: int = 50) -> int:
    """Upsert documents/chunks. Same version is not duplicated. Obsolete versions stay but status=obsolete."""
    prepared: list[tuple] = []
    texts: list[str] = []
    for doc in docs:
        parts = chunk_text(doc["text"], chunk_size, chunk_overlap)
        for idx, part in enumerate(parts):
            chunk_id = f"{doc['document_id']}:v{doc['version']}:{idx}"
            prepared.append((chunk_id, doc, idx, part))
            texts.append(part)

    # Embed in small batches so a long Ollama call does not sit on a DB txn.
    vectors: list[list[float]] = []
    batch = 8
    for i in range(0, len(texts), batch):
        vectors.extend(embed_texts(texts[i : i + batch]))

    with connect() as conn:
        with conn.transaction():
            for doc in docs:
                conn.execute(
                    """
                    INSERT INTO documents(document_id, version, title, text, scope, tenant_id, status, source_kind)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (document_id, version) DO UPDATE SET
                        title=EXCLUDED.title,
                        text=EXCLUDED.text,
                        scope=EXCLUDED.scope,
                        tenant_id=EXCLUDED.tenant_id,
                        status=EXCLUDED.status,
                        source_kind=EXCLUDED.source_kind
                    """,
                    (
                        doc["document_id"],
                        doc["version"],
                        doc["title"],
                        doc["text"],
                        doc["scope"],
                        doc.get("tenant_id"),
                        doc["status"],
                        doc.get("source_kind"),
                    ),
                )
        for i in range(0, len(prepared), batch):
            chunk = list(zip(prepared[i : i + batch], vectors[i : i + batch]))
            with connect() as conn:
                with conn.transaction():
                    for (chunk_id, doc, idx, part), vec in chunk:
                        conn.execute(
                            """
                            INSERT INTO chunks(chunk_id, document_id, version, chunk_index, scope, tenant_id, status, text, embedding)
                            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                            ON CONFLICT (document_id, version, chunk_index) DO UPDATE SET
                                text=EXCLUDED.text,
                                status=EXCLUDED.status,
                                scope=EXCLUDED.scope,
                                tenant_id=EXCLUDED.tenant_id,
                                embedding=EXCLUDED.embedding
                            """,
                            (
                                chunk_id,
                                doc["document_id"],
                                doc["version"],
                                idx,
                                doc["scope"],
                                doc.get("tenant_id"),
                                doc["status"],
                                part,
                                vec,
                            ),
                        )
        with connect() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE chunks c SET status = d.status
                    FROM documents d
                    WHERE c.document_id = d.document_id AND c.version = d.version
                    """
                )
                conn.execute(
                    """
                    INSERT INTO meta(key, value) VALUES ('index', %s::jsonb)
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                    """,
                    (json.dumps({"documents": len(docs), "chunks": len(prepared)}),),
                )
    return len(prepared)


def accessible(scope: str, doc_tenant: str | None, user: dict[str, str]) -> bool:
    if scope == "public":
        return True
    if doc_tenant != user["tenant_id"]:
        return False
    if scope == "tenant":
        return True
    if scope == "operator":
        return user["role"] == "operator"
    return False


def search_knowledge(
    query: str,
    user: dict[str, str],
    *,
    top_k: int = 4,
    min_score: float = 0.15,
) -> dict[str, Any]:
    qvec = embed_query(query)
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT chunk_id, document_id, version, chunk_index, scope, tenant_id, text,
                   1 - (embedding <=> %s::vector) AS score
            FROM chunks
            WHERE status = 'current'
            ORDER BY embedding <=> %s::vector
            LIMIT %s
            """,
            (qvec, qvec, max(top_k * 5, 20)),
        ).fetchall()

    filtered = []
    blocked = []
    for row in rows:
        item = dict(row)
        if accessible(item["scope"], item["tenant_id"], user):
            if float(item["score"]) >= min_score:
                filtered.append(item)
        else:
            blocked.append(
                {
                    "chunk_id": item["chunk_id"],
                    "document_id": item["document_id"],
                    "reason": "access_denied",
                    "scope": item["scope"],
                }
            )
        if len(filtered) >= top_k:
            break

    return {
        "hits": [
            {
                "chunk_id": h["chunk_id"],
                "document_id": h["document_id"],
                "version": h["version"],
                "score": float(h["score"]),
                "text": h["text"],
                "scope": h["scope"],
            }
            for h in filtered
        ],
        "blocked": blocked,
        "query": query,
    }
