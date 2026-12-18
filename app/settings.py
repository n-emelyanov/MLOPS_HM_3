from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str = "postgresql://nimbus:nimbus@localhost:5433/nimbus"
    domain_api_url: str = "http://localhost:8081"
    config_dir: str = "configs"
    data_dir: str = "data"
    work_dir: str = "work/app"
    agent_config: str = "baseline"

    token_alice: str = "token-alice"
    token_anton: str = "token-anton"
    token_olga: str = "token-olga"
    token_boris: str = "token-boris"

    llm_api_base: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    embedding_model: str = "text-embedding-3-small"
    embedding_dim: int = 768

    max_agent_steps: int = 8
    max_tool_calls: int = 6
    max_input_tokens: int = 8000
    max_output_tokens: int = 800
    request_timeout_sec: int = 90

    class Config:
        env_file = ".env"
        extra = "ignore"

    def token_map(self) -> dict[str, dict]:
        return {
            self.token_alice: {"user_id": "alice", "tenant_id": "aurora", "role": "user"},
            self.token_anton: {"user_id": "anton", "tenant_id": "aurora", "role": "user"},
            self.token_olga: {"user_id": "olga", "tenant_id": "aurora", "role": "operator"},
            self.token_boris: {"user_id": "boris", "tenant_id": "borealis", "role": "user"},
        }

    mock_llm: bool = False

    def mock_mode(self) -> bool:
        if self.mock_llm:
            return True
        return not bool(self.llm_api_key.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()


def load_agent_config(name: str | None = None) -> dict:
    settings = get_settings()
    cfg_name = name or settings.agent_config
    path = Path(settings.config_dir) / f"{cfg_name}.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["_path"] = str(path)
    return data
