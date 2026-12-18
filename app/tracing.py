from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from db import connect


@dataclass
class Tracer:
    request_id: str
    trace_id: str = field(default_factory=lambda: f"tr_{uuid.uuid4().hex[:12]}")
    spans: list[dict[str, Any]] = field(default_factory=list)
    t0: float = field(default_factory=time.perf_counter)
    first_text_at: float | None = None

    def span(self, name: str, **attrs: Any) -> dict[str, Any]:
        item = {
            "span_id": f"sp_{uuid.uuid4().hex[:8]}",
            "name": name,
            "ts": time.time(),
            "attrs": attrs,
        }
        self.spans.append(item)
        return item

    def mark_first_text(self) -> None:
        if self.first_text_at is None:
            self.first_text_at = time.perf_counter()

    def metrics(self) -> dict[str, Any]:
        now = time.perf_counter()
        return {
            "duration_ms": round((now - self.t0) * 1000, 2),
            "ttft_ms": round((self.first_text_at - self.t0) * 1000, 2) if self.first_text_at else None,
        }

    def save(self) -> None:
        with connect() as conn:
            conn.execute(
                """
                INSERT INTO traces(trace_id, request_id, spans)
                VALUES (%s,%s,%s::jsonb)
                ON CONFLICT (trace_id) DO UPDATE SET spans=EXCLUDED.spans
                """,
                (self.trace_id, self.request_id, json.dumps(self.spans, ensure_ascii=False)),
            )
            conn.commit()
