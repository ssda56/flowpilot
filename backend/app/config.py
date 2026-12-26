from __future__ import annotations

from functools import lru_cache
from typing import Any
from urllib.parse import unquote, urlparse

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "dev"
    mysql_url: str = "mysql+aiomysql://user:pass@127.0.0.1:3306/flowpilot"
    mysql_sync_url: str = "mysql+pymysql://user:pass@127.0.0.1:3306/flowpilot"
    checkpoint_db_uri: str = "mysql://user:pass@127.0.0.1:3306/flowpilot_checkpoints"
    test_mysql_url: str = "mysql+aiomysql://user:pass@127.0.0.1:3306/flowpilot_test"
    test_checkpoint_db_uri: str = "mysql://user:pass@127.0.0.1:3306/flowpilot_test_checkpoints"

    mysql_pool_size: int = 5
    mysql_max_overflow: int = 5
    mysql_pool_recycle: int = 1800

    redis_url: str = "redis://127.0.0.1:6379/0"
    qdrant_url: str = "http://127.0.0.1:6333"

    llm_provider: str = "mock"
    llm_model: str = "deepseek-chat"
    llm_api_key: str = ""
    embedding_model: str = "BAAI/bge-small-zh-v1.5"
    agent_mode: str = "delegated"

    travel_mode: str = "replay"
    amap_api_key: str = ""
    openweather_api_key: str = ""

    langfuse_enabled: bool = False
    langfuse_base_url: str = ""
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""

    def get_checkpoint_pool_kwargs(self, *, use_test_db: bool = False) -> dict[str, Any]:
        """Build aiomysql.create_pool kwargs with URL-unquoted password.

        Workaround for langgraph-checkpoint-mysql==3.0.0 where parse_conn_string()
        does not unquote percent-encoded characters (e.g. %26) in passwords.
        """
        uri = self.test_checkpoint_db_uri if use_test_db else self.checkpoint_db_uri
        parsed = urlparse(uri)
        return {
            "host": parsed.hostname or "127.0.0.1",
            "port": parsed.port or 3306,
            "user": unquote(parsed.username or ""),
            "password": unquote(parsed.password or ""),
            "db": parsed.path.lstrip("/"),
            "minsize": 1,
            "maxsize": 3,
            "autocommit": True,
            "charset": "utf8mb4",
            "init_command": "SET time_zone = '+00:00'",
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
