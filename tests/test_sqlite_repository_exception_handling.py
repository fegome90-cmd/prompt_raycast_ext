"""Test SQLite repository handles specific exceptions correctly."""

import asyncio
import time
from types import SimpleNamespace

import aiosqlite
import pytest

from hemdov.domain.entities.prompt_history import PromptHistory
from hemdov.domain.errors import PersistenceOperationError
from hemdov.infrastructure.config import Settings
from hemdov.infrastructure.persistence import sqlite_prompt_repository as sqlite_repo_module
from hemdov.infrastructure.persistence.sqlite_prompt_repository import (
    SQLitePromptRepository,
)


def _make_history() -> PromptHistory:
    return PromptHistory(
        original_idea="original idea",
        context="",
        improved_prompt="improved prompt",
        role="role",
        directive="directive",
        framework="general",
        guardrails=["guardrail one"],
        backend="simple",
        model="model",
        provider="provider",
    )


def _make_repo(*, close_timeout_seconds: float = 0.25) -> SQLitePromptRepository:
    return SQLitePromptRepository(
        Settings(SQLITE_DB_PATH=":memory:"),
        close_timeout_seconds=close_timeout_seconds,
    )


@pytest.mark.asyncio
async def test_repository_handles_aiosqlite_error():
    """Repository should handle aiosqlite.Error gracefully during configure."""
    # Use in-memory database for testing
    settings = Settings(SQLITE_DB_PATH=":memory:")
    repo = SQLitePromptRepository(settings)

    # First connection triggers initialization - should succeed
    conn = await repo._get_connection()
    assert conn is not None
    await repo.close()


@pytest.mark.asyncio
async def test_propagates_keyboard_interrupt():
    """Repository should propagate KeyboardInterrupt during configure."""
    settings = Settings(SQLITE_DB_PATH=":memory:")
    repo = SQLitePromptRepository(settings)

    # Mock configure to raise KeyboardInterrupt
    original = repo._configure_connection

    async def mock_configure_with_interrupt(conn):
        raise KeyboardInterrupt()

    repo._configure_connection = mock_configure_with_interrupt

    # Should raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        await repo._get_connection()

    # Restore original
    repo._configure_connection = original


@pytest.mark.parametrize(
    ("error_factory", "stage"),
    [
        pytest.param(
            lambda: aiosqlite.OperationalError("database locked"),
            "connect",
            id="connect-operational-error",
        ),
        pytest.param(
            lambda: OSError("disk I/O error"),
            "connect",
            id="connect-os-error",
        ),
        pytest.param(
            lambda: aiosqlite.OperationalError("execute failed"),
            "execute",
            id="execute-operational-error",
        ),
        pytest.param(
            lambda: OSError("execute I/O error"),
            "execute",
            id="execute-os-error",
        ),
        pytest.param(
            lambda: aiosqlite.OperationalError("commit failed"),
            "commit",
            id="commit-operational-error",
        ),
        pytest.param(
            lambda: OSError("commit I/O error"),
            "commit",
            id="commit-os-error",
        ),
    ],
)
@pytest.mark.asyncio
async def test_save_translates_driver_errors_to_persistence_operation_error(
    monkeypatch, error_factory, stage
):
    """save() should translate aiosqlite.Error/OSError into PersistenceOperationError."""
    error = error_factory()
    repo = _make_repo()

    async def failing_get_connection():
        raise error

    if stage == "connect":
        monkeypatch.setattr(repo, "_get_connection", failing_get_connection)
    else:
        cursor = SimpleNamespace(lastrowid=1)
        conn = SimpleNamespace()

        async def fake_execute(*args, **kwargs):
            if stage == "execute":
                raise error
            return cursor

        async def fake_commit():
            if stage == "commit":
                raise error

        conn.execute = fake_execute
        conn.commit = fake_commit

        async def working_get_connection():
            return conn

        monkeypatch.setattr(repo, "_get_connection", working_get_connection)

    with pytest.raises(
        PersistenceOperationError,
        match=f"SQLite save failed: {type(error).__name__}",
    ) as exc_info:
        await repo.save(_make_history())

    assert exc_info.value.__cause__ is error


@pytest.mark.parametrize(
    "error_factory",
    [
        pytest.param(lambda: RuntimeError("configure failed"), id="runtime-error"),
        pytest.param(lambda: KeyboardInterrupt(), id="keyboard-interrupt"),
        pytest.param(lambda: asyncio.CancelledError(), id="cancelled-error"),
        pytest.param(
            lambda: aiosqlite.OperationalError("configure failed"),
            id="operational-error",
        ),
        pytest.param(lambda: OSError("configure I/O failed"), id="os-error"),
    ],
)
@pytest.mark.asyncio
async def test_get_connection_clears_connection_and_reraises_untouched(
    monkeypatch, error_factory
):
    """_get_connection() should clear _connection and re-raise original exceptions."""
    error = error_factory()
    repo = _make_repo()

    async def failing_configure(conn):
        assert repo._connection is conn
        raise error

    monkeypatch.setattr(repo, "_configure_connection", failing_configure)

    with pytest.raises(type(error)) as exc_info:
        await repo._get_connection()

    assert exc_info.value is error
    assert repo._connection is None


@pytest.mark.asyncio
async def test_cache_methods_preserve_fallbacks_when_get_connection_raises(
    monkeypatch,
):
    """All four cache fallbacks must survive an aiosqlite.OperationalError."""
    repo = _make_repo()

    async def failing_get_connection():
        raise aiosqlite.OperationalError("database locked")

    monkeypatch.setattr(repo, "_get_connection", failing_get_connection)

    assert await repo.get_cached_prompt("cache-key") is None
    assert await repo.delete_cached_prompt("cache-key") is False
    assert await repo.get_cache_stats() == {}
    assert await repo.clear_cache() == 0


@pytest.mark.parametrize(
    "error_factory",
    [
        pytest.param(lambda: RuntimeError("configure failed"), id="runtime-error"),
        pytest.param(lambda: asyncio.CancelledError(), id="cancelled-error"),
    ],
)
@pytest.mark.asyncio
async def test_get_connection_bounds_delayed_cleanup(
    monkeypatch, error_factory
):
    """Setup failure cleanup should be bounded and still clear _connection."""
    error = error_factory()
    repo = _make_repo(close_timeout_seconds=0.05)
    close_started = False

    class SlowCloseConnection:
        def __init__(self):
            self.row_factory = None

        async def close(self):
            nonlocal close_started
            close_started = True
            await asyncio.sleep(2.0)

    fake_conn = SlowCloseConnection()

    async def fake_connect(db_path):
        assert repo._connection is None
        return fake_conn

    async def failing_configure(conn):
        assert repo._connection is conn
        raise error

    monkeypatch.setattr(sqlite_repo_module.aiosqlite, "connect", fake_connect)
    monkeypatch.setattr(repo, "_configure_connection", failing_configure)

    started = time.perf_counter()
    with pytest.raises(type(error)) as exc_info:
        await repo._get_connection()
    elapsed = time.perf_counter() - started

    assert elapsed < 0.5
    assert close_started is True
    assert repo._connection is None
    assert exc_info.value is error


@pytest.mark.parametrize("invalid_timeout", [0, -1, True])
def test_close_timeout_seconds_validation(invalid_timeout):
    """close_timeout_seconds must be a positive non-boolean number."""
    with pytest.raises(ValueError, match="close_timeout_seconds"):
        SQLitePromptRepository(
            Settings(SQLITE_DB_PATH=":memory:"),
            close_timeout_seconds=invalid_timeout,
        )
