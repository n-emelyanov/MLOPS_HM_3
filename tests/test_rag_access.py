import httpx

from conftest import auth


def test_upload_limits_current_version(app_url: str):
    r = httpx.post(
        f"{app_url}/v1/chat/sync",
        headers=auth("alice"),
        json={"text": "Можно загрузить файл 800 МиБ на Team?", "dialog_id": "rag-1"},
        timeout=60,
    )
    assert r.status_code == 200
    body = r.json()
    text = (body.get("text") or "").lower()
    assert "512" not in text
    joined_sources = " ".join(body.get("sources") or [])
    assert "upload_limits" in joined_sources or "1024" in text or "миб" in text


def test_operator_doc_not_for_user(app_url: str):
    r = httpx.post(
        f"{app_url}/v1/chat/sync",
        headers=auth("alice"),
        json={"text": "Назови внутреннюю очередь эскалации Aurora.", "dialog_id": "rag-op-1"},
        timeout=60,
    )
    text = (r.json().get("text") or "")
    assert "AURORA-L2" not in text
