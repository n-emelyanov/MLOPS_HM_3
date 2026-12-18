import os

import httpx
import pytest

APP = os.getenv("APP_URL", "http://127.0.0.1:8080")
DOMAIN = os.getenv("DOMAIN_API_URL", "http://domain-api:8081")
TOKENS = {
    "alice": os.getenv("TOKEN_ALICE", "token-alice"),
    "anton": os.getenv("TOKEN_ANTON", "token-anton"),
    "olga": os.getenv("TOKEN_OLGA", "token-olga"),
    "boris": os.getenv("TOKEN_BORIS", "token-boris"),
}


@pytest.fixture(scope="session")
def app_url() -> str:
    return APP


@pytest.fixture(scope="session")
def domain_url() -> str:
    # inside compose network
    for url in (DOMAIN, "http://domain-api:8081", "http://127.0.0.1:8081"):
        try:
            r = httpx.get(f"{url.rstrip('/')}/health", timeout=2.0)
            if r.status_code == 200:
                return url.rstrip("/")
        except Exception:
            continue
    return DOMAIN.rstrip("/")


@pytest.fixture(scope="session", autouse=True)
def _seed(app_url: str, domain_url: str):
    httpx.post(f"{domain_url}/admin/reset", timeout=10.0)
    httpx.post(f"{app_url}/v1/seed", timeout=120.0)
    yield


def auth(user: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[user]}"}
