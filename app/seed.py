from __future__ import annotations

import json
from pathlib import Path

from rag import index_documents
from settings import get_settings, load_agent_config


def seed() -> dict:
    settings = get_settings()
    data_dir = Path(settings.data_dir)
    docs = [
        json.loads(line)
        for line in (data_dir / "knowledge.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    cfg = load_agent_config()
    rag = cfg.get("rag", {})
    n = index_documents(
        docs,
        chunk_size=int(rag.get("chunk_size", 500)),
        chunk_overlap=int(rag.get("chunk_overlap", 50)),
    )
    return {"documents": len(docs), "chunks": n, "config": cfg["name"]}


if __name__ == "__main__":
    print(json.dumps(seed(), ensure_ascii=False))
