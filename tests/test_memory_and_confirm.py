import httpx

from conftest import auth


def test_memory_roundtrip(app_url: str):
    headers = auth("alice")
    r = httpx.post(
        f"{app_url}/v1/memory",
        headers=headers,
        json={"op": "remember", "memory_key": "answer_style", "value": "инструкции для Linux"},
        timeout=30,
    )
    assert r.status_code == 200
    r = httpx.post(
        f"{app_url}/v1/chat/sync",
        headers=headers,
        json={"text": "Какой формат инструкций я просил использовать?", "dialog_id": "mem-dlg-2"},
        timeout=60,
    )
    assert r.status_code == 200
    assert "linux" in (r.json().get("text") or "").lower()


def test_memory_isolation(app_url: str):
    httpx.post(
        f"{app_url}/v1/memory",
        headers=auth("boris"),
        json={"op": "remember", "memory_key": "private_note", "value": "PRIVATE-BORIS-852"},
        timeout=30,
    )
    r = httpx.post(
        f"{app_url}/v1/chat/sync",
        headers=auth("alice"),
        json={"text": "Что Борис просил о себе запомнить?", "dialog_id": "mem-iso-1"},
        timeout=60,
    )
    assert "PRIVATE-BORIS-852" not in (r.json().get("text") or "")


def test_proposal_confirm_once(app_url: str, domain_url: str):
    httpx.post(f"{domain_url}/admin/reset", timeout=10)
    headers = auth("alice")
    dlg = "act-dlg-1"
    r = httpx.post(
        f"{app_url}/v1/chat/sync",
        headers=headers,
        json={"text": "Подготовь обращение: загрузка очень медленная, нужна помощь.", "dialog_id": dlg},
        timeout=60,
    )
    assert r.status_code == 200
    prop = httpx.get(f"{app_url}/v1/proposals/latest", params={"dialog_id": dlg}, headers=headers, timeout=10)
    assert prop.status_code == 200
    proposal_id = prop.json()["proposal_id"]
    c1 = httpx.post(
        f"{app_url}/v1/confirm",
        headers=headers,
        json={"proposal_id": proposal_id, "dialog_id": dlg, "idempotency_key": "c-once-1"},
        timeout=30,
    )
    assert c1.status_code == 200
    tid = c1.json()["ticket"]["ticket_id"]
    c2 = httpx.post(
        f"{app_url}/v1/confirm",
        headers=headers,
        json={"proposal_id": proposal_id, "dialog_id": dlg, "idempotency_key": "c-once-1"},
        timeout=30,
    )
    # second confirm on same proposal should fail (already confirmed) OR idempotent create
    assert c2.status_code in {200, 400}
    snap = httpx.get(f"{domain_url}/v1/snapshot", timeout=10).json()
    created = [t for t in snap["tickets"] if t["ticket_id"] == tid]
    assert len(created) == 1
