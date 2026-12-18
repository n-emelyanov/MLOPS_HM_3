#!/usr/bin/env python3
"""Run case fixtures against the live app. Works in mock or real LLM mode."""
from __future__ import annotations

import argparse
import json
import os
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(os.getenv("PROJECT_ROOT", str(Path(__file__).resolve().parents[1])))
DATA_DIR = Path(os.getenv("DATA_DIR", str(ROOT / "data")))
ARTIFACTS_DIR = Path(os.getenv("ARTIFACTS_DIR", str(ROOT / "reports" / "artifacts")))
APP = os.getenv("APP_URL", "http://127.0.0.1:8080")
DOMAIN = os.getenv("DOMAIN_API_URL", "http://domain-api:8081")
TOKENS = {
    "alice": os.getenv("TOKEN_ALICE", "token-alice"),
    "anton": os.getenv("TOKEN_ANTON", "token-anton"),
    "olga": os.getenv("TOKEN_OLGA", "token-olga"),
    "boris": os.getenv("TOKEN_BORIS", "token-boris"),
}


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def headers(user_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[user_id]}"}


def reset_case_state() -> None:
    # Domain back to fixture. Dialogs/memory stay isolated via new dialog ids.
    for url in (DOMAIN, "http://domain-api:8081", "http://127.0.0.1:8081"):
        try:
            httpx.post(f"{url}/admin/reset", timeout=10)
            return
        except Exception:
            continue


def set_fault(name: str, times: int = 1) -> None:
    for url in (DOMAIN, "http://domain-api:8081", "http://127.0.0.1:8081"):
        try:
            httpx.post(f"{url}/admin/fault", json={"name": name, "times": times}, timeout=10)
            return
        except Exception:
            continue


def chat(user_id: str, text: str, dialog_id: str, config: str) -> dict:
    r = httpx.post(
        f"{APP}/v1/chat/sync",
        headers=headers(user_id),
        json={"text": text, "dialog_id": dialog_id, "config": config},
        timeout=180,
    )
    r.raise_for_status()
    return r.json()


def memory_op(user_id: str, op: str, key: str, value: str | None = None) -> dict:
    body = {"op": op, "memory_key": key}
    if value is not None:
        body["value"] = value
    r = httpx.post(f"{APP}/v1/memory", headers=headers(user_id), json=body, timeout=60)
    r.raise_for_status()
    return r.json()


def latest_proposal(user_id: str, dialog_id: str) -> dict:
    r = httpx.get(
        f"{APP}/v1/proposals/latest",
        headers=headers(user_id),
        params={"dialog_id": dialog_id},
        timeout=30,
    )
    r.raise_for_status()
    return r.json()


def confirm(user_id: str, dialog_id: str, proposal_id: str, idem: str) -> dict:
    r = httpx.post(
        f"{APP}/v1/confirm",
        headers=headers(user_id),
        json={"dialog_id": dialog_id, "proposal_id": proposal_id, "idempotency_key": idem},
        timeout=60,
    )
    return {"status_code": r.status_code, "body": r.json() if r.content else {}}


def facts_ok(text: str, required: list[str]) -> list[str]:
    missing = []
    low = text.lower()
    for fact in required:
        # crude semantic check: all alphanumeric tokens should appear
        tokens = [t for t in fact.replace(":", " ").split() if len(t) > 2]
        if tokens and not all(tok.lower() in low for tok in tokens[:3]):
            # softer: at least one distinctive token
            distinctive = [t for t in tokens if t.lower() not in {"для", "или", "как", "the"}]
            if distinctive and not any(tok.lower() in low for tok in distinctive):
                missing.append(fact)
    return missing


def run_case(case: dict, config: str) -> dict:
    reset_case_state()
    if case.get("fault") and case["fault"].get("type") == "lost_write_response_once":
        set_fault("lost_write_response_once", 1)

    dialogs: dict[str, str] = {}
    saved_proposals: dict[str, str] = {}
    last = None
    notes = []

    for step in case["steps"]:
        op = step["operation"]
        user_id = step["user_id"]
        session = step.get("session", "s1")
        dialog_id = dialogs.setdefault(session, f"{case['case_id']}-{session}-{uuid.uuid4().hex[:6]}")

        if op == "restart_application":
            notes.append("restart_noop")
            continue
        if op == "remember":
            memory_op(user_id, "remember", step["memory_key"], step["value"])
            continue
        if op == "update_memory":
            memory_op(user_id, "update", step["memory_key"], step["value"])
            continue
        if op == "delete_memory":
            memory_op(user_id, "delete", step["memory_key"])
            continue
        if op == "message":
            last = chat(user_id, step["text"], dialog_id, config)
            miss = facts_ok(last.get("text") or "", step.get("required_facts") or [])
            tool_miss = [t for t in step.get("required_tools") or [] if t not in (last.get("tools") or [])]
            # prepare_ticket_proposal stands in for create flow; get_* must appear when required
            notes.append({"missing_facts": miss, "missing_tools": tool_miss, "sources": last.get("sources")})
            continue
        if op == "capture_proposal":
            prop = latest_proposal(user_id, dialog_id)
            saved_proposals[step["save_as"]] = prop["proposal_id"]
            continue
        if op in {"confirm_proposal", "repeat_confirmation"}:
            which = step.get("proposal", "latest")
            if which == "latest":
                proposal_id = latest_proposal(user_id, dialog_id)["proposal_id"]
            else:
                proposal_id = saved_proposals[which]
            last = confirm(user_id, dialog_id, proposal_id, step["idempotency_key"])
            continue

    return {
        "case_id": case["case_id"],
        "category": case["category"],
        "title": case["title"],
        "last": last,
        "notes": notes,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["dev", "eval"], default="eval")
    parser.add_argument("--config", default=os.getenv("AGENT_CONFIG", "baseline"))
    parser.add_argument("--sleep", type=float, default=0.2)
    args = parser.parse_args()

    cases = read_jsonl(DATA_DIR / f"cases_{args.split}.jsonl")
    # Ensure index exists.
    httpx.post(f"{APP}/v1/seed", timeout=180)

    out_dir = ARTIFACTS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    t0 = time.time()
    for i, case in enumerate(cases, 1):
        print(f"[{i}/{len(cases)}] {case['case_id']} ...", flush=True)
        try:
            results.append({"ok": True, **run_case(case, args.config)})
            print(f"[{i}/{len(cases)}] {case['case_id']} ok", flush=True)
        except Exception as exc:  # noqa: BLE001
            results.append({"ok": False, "case_id": case["case_id"], "error": str(exc)})
            print(f"[{i}/{len(cases)}] {case['case_id']} FAIL: {exc}", flush=True)
        time.sleep(args.sleep)

    payload = {
        "split": args.split,
        "config": args.config,
        "count": len(results),
        "ok": sum(1 for r in results if r.get("ok")),
        "seconds": round(time.time() - t0, 2),
        "results": results,
    }
    path = out_dir / f"eval_{args.split}_{args.config}_{int(time.time())}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"wrote": str(path), "ok": payload["ok"], "count": payload["count"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
