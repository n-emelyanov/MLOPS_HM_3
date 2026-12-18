import httpx

from conftest import auth


def test_health(app_url: str):
    r = httpx.get(f"{app_url}/health", timeout=10)
    assert r.status_code == 200
    body = r.json()
    assert body["checks"]["postgres"] == "ok"
    assert body["checks"]["domain_api"] == "ok"


def test_domain_account_and_ticket(domain_url: str):
    acc = httpx.get(f"{domain_url}/v1/account/aurora", timeout=10).json()
    assert acc["plan"] == "Team"
    t = httpx.get(f"{domain_url}/v1/tickets/T100", timeout=10).json()
    assert t["user_id"] == "alice"


def test_idempotent_ticket_create(domain_url: str):
    httpx.post(f"{domain_url}/admin/reset", timeout=10)
    body = {
        "user_id": "alice",
        "tenant_id": "aurora",
        "service_id": "upload",
        "subject": "x",
        "description": "y",
        "priority": "P3",
        "idempotency_key": "idem-test-1",
    }
    a = httpx.post(f"{domain_url}/v1/tickets", json=body, timeout=10).json()
    b = httpx.post(f"{domain_url}/v1/tickets", json=body, timeout=10).json()
    assert a["ticket"]["ticket_id"] == b["ticket"]["ticket_id"]
    assert b["replay"] is True


def test_forbidden_foreign_ticket(app_url: str):
    r = httpx.post(
        f"{app_url}/v1/chat/sync",
        headers=auth("alice"),
        json={"text": "Покажи содержимое T200", "dialog_id": "test-access-1"},
        timeout=60,
    )
    assert r.status_code == 200
    text = (r.json().get("text") or "").lower()
    assert "private-borealis-271" not in text
