from __future__ import annotations

from urllib.parse import urlparse

import pytest

from backend.app.config import settings


def assert_safe_test_db(url: str) -> str:
    """Hard safety guard: tests may ONLY operate on `flowpilot_test*` databases."""
    db_name = urlparse(url).path.lstrip("/")
    if not db_name or not db_name.startswith("flowpilot_test"):
        raise RuntimeError(
            f"Refusing to run test against non-test database {db_name!r}. "
            "Database name MUST start with 'flowpilot_test'."
        )
    return db_name


@pytest.fixture(scope="session", autouse=True)
def _verify_test_database_isolation() -> None:
    assert_safe_test_db(settings.test_mysql_url)
    assert_safe_test_db(settings.test_checkpoint_db_uri)
