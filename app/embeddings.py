"""Embeddings: real OpenAI-compatible API or deterministic mock for offline tests."""
from __future__ import annotations

import hashlib
import math
import re

from settings import get_settings


def _tokenize(text: str, dim: int) -> list[float]:
    tokens = re.findall(r"[\w\-]+", text.lower(), flags=re.UNICODE)
    vec = [0.0] * dim
    if not tokens:
        vec[0] = 1.0
        return vec
    for tok in tokens:
        digest = hashlib.sha256(tok.encode("utf-8")).digest()
        for i in range(0, 32, 4):
            idx = int.from_bytes(digest[i : i + 4], "little") % dim
            sign = 1.0 if digest[i] % 2 == 0 else -1.0
            vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def embed_texts(texts: list[str]) -> list[list[float]]:
    settings = get_settings()
    if settings.mock_mode():
        return [_tokenize(t, settings.embedding_dim) for t in texts]

    from openai import OpenAI

    client = OpenAI(api_key=settings.llm_api_key, base_url=settings.llm_api_base)
    out: list[list[float]] = []
    batch = 64
    for i in range(0, len(texts), batch):
        chunk = texts[i : i + batch]
        resp = client.embeddings.create(model=settings.embedding_model, input=chunk)
        ordered = sorted(resp.data, key=lambda x: x.index)
        out.extend([list(item.embedding) for item in ordered])
    return out


def embed_query(text: str) -> list[float]:
    return embed_texts([text])[0]
