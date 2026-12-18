#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import statistics
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

APP = os.getenv("APP_URL", "http://127.0.0.1:8080")
TOKEN = os.getenv("TOKEN_ALICE", "token-alice")
ARTIFACTS_DIR = Path(os.getenv("ARTIFACTS_DIR", "reports/artifacts"))

MIX = [
    "Можно загрузить файл 800 МиБ на Team?",
    "Какой у моей организации сейчас тариф?",
    "Есть ли сейчас проблема с загрузкой у нас?",
    "В какой стране расположен каждый физический диск NimbusDesk?",
]


def one(config: str, i: int) -> dict:
    t0 = time.perf_counter()
    try:
        r = httpx.post(
            f"{APP}/v1/chat/sync",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={
                "text": MIX[i % len(MIX)],
                "dialog_id": f"load-{uuid.uuid4().hex[:8]}",
                "config": config,
            },
            timeout=180,
        )
        ok = r.status_code == 200
        body = r.json() if r.content else {}
        ttft = (body.get("metrics") or {}).get("ttft_ms")
        return {
            "ok": ok,
            "status_code": r.status_code,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            "ttft_ms": ttft,
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "latency_ms": round((time.perf_counter() - t0) * 1000, 2)}


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    k = (len(values) - 1) * p
    f = int(k)
    c = min(f + 1, len(values) - 1)
    if f == c:
        return values[f]
    return values[f] + (values[c] - values[f]) * (k - f)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="baseline")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--requests", type=int, default=30)
    parser.add_argument("--warmup", type=int, default=3)
    args = parser.parse_args()

    for i in range(args.warmup):
        one(args.config, i)

    t0 = time.perf_counter()
    rows = []
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futs = [pool.submit(one, args.config, i) for i in range(args.requests)]
        for fut in as_completed(futs):
            rows.append(fut.result())
    elapsed = time.time() - t0 if False else time.perf_counter() - t0
    lat = [r["latency_ms"] for r in rows]
    ttft = [r["ttft_ms"] for r in rows if r.get("ttft_ms") is not None]
    ok = sum(1 for r in rows if r.get("ok"))
    summary = {
        "config": args.config,
        "concurrency": args.concurrency,
        "requests": args.requests,
        "success": ok,
        "errors": args.requests - ok,
        "p50_latency_ms": percentile(lat, 0.50),
        "p95_latency_ms": percentile(lat, 0.95),
        "p50_ttft_ms": percentile(ttft, 0.50),
        "p95_ttft_ms": percentile(ttft, 0.95),
        "rps": round(args.requests / elapsed, 3) if elapsed else None,
        "mean_latency_ms": round(statistics.mean(lat), 2) if lat else None,
        "rows": rows,
    }
    out = ARTIFACTS_DIR / f"load_c{args.concurrency}_{args.config}_{int(time.time())}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in summary if k != "rows"}, ensure_ascii=False, indent=2))
    print("wrote", out)


if __name__ == "__main__":
    main()
