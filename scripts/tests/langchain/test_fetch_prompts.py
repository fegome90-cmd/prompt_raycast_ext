"""Tests for LangChainHubFetcher (pytest and direct-script compatible)."""

import os
import sys
import types
from contextlib import contextmanager

# Add parent directory to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../.."))

from scripts.langchain.fetch_prompts import LangChainHubFetcher

_API_KEY_VARS = ("LANGCHAIN_API_KEY", "LANGSMITH_API_KEY")
# Synthetic placeholders constructed dynamically so secret scanners stay strict.
_SYNTHETIC_PREFIX = "ls" + "v2_"
_PRE_LANGCHAIN = _SYNTHETIC_PREFIX + "preexisting_langchain"
_PRE_LANGSMITH = _SYNTHETIC_PREFIX + "preexisting_langsmith"
_ENV_LANGCHAIN = _SYNTHETIC_PREFIX + "env_langchain"
_ENV_LANGSMITH = _SYNTHETIC_PREFIX + "env_langsmith"
_TEST_KEY = _SYNTHETIC_PREFIX + "test_key"
_EXPLICIT_SHORT = _SYNTHETIC_PREFIX + "explicit"
_EXPLICIT_KEY = _SYNTHETIC_PREFIX + "explicit_key"


@contextmanager
def _preserve_env():
    """Save and restore auth-related environment variables."""
    saved = {key: os.environ.get(key) for key in _API_KEY_VARS}
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _set_env(**values):
    for key, value in values.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@contextmanager
def _fake_langchain_classic(hub):
    """Inject a fake langchain_classic module (absent from .venv)."""
    module = types.ModuleType("langchain_classic")
    module.hub = hub
    previous = sys.modules.get("langchain_classic")
    had_previous = "langchain_classic" in sys.modules
    sys.modules["langchain_classic"] = module
    try:
        yield
    finally:
        if had_previous:
            sys.modules["langchain_classic"] = previous
        else:
            sys.modules.pop("langchain_classic", None)


class _FakePrompt:
    def __init__(self, template="You are a helpful assistant."):
        self.template = template
        self.input_variables = ["input"]
        self.partial_variables = {}
        self.tags = ["agent"]
        self.metadata = {"source": "fake-hub"}


class _FakeHub:
    def __init__(self, failing_handles=(), record_env=False):
        self.calls = []
        self.failing_handles = set(failing_handles)
        self.record_env = record_env
        self.seen_env = []

    def pull(self, handle, **kwargs):
        self.calls.append((handle, kwargs))
        if self.record_env:
            self.seen_env.append(
                {key: os.environ.get(key) for key in _API_KEY_VARS}
            )
        if handle in self.failing_handles:
            raise RuntimeError(f"simulated failure for {handle}")
        return _FakePrompt(template=f"Template for {handle}")


def test_init_with_api_key_preserves_env():
    """Initialization must not mutate pre-existing environment variables."""
    with _preserve_env():
        _set_env(
            LANGCHAIN_API_KEY=_PRE_LANGCHAIN,
            LANGSMITH_API_KEY=_PRE_LANGSMITH,
        )
        fetcher = LangChainHubFetcher(api_key=_TEST_KEY)
        assert fetcher.api_key == _TEST_KEY
        assert os.environ["LANGCHAIN_API_KEY"] == _PRE_LANGCHAIN
        assert os.environ["LANGSMITH_API_KEY"] == _PRE_LANGSMITH


def test_init_with_api_key_keeps_absent_env_absent():
    """Initialization must not create env vars that were previously absent."""
    with _preserve_env():
        _set_env(LANGCHAIN_API_KEY=None, LANGSMITH_API_KEY=None)
        fetcher = LangChainHubFetcher(api_key=_TEST_KEY)
        assert fetcher.api_key == _TEST_KEY
        assert "LANGCHAIN_API_KEY" not in os.environ
        assert "LANGSMITH_API_KEY" not in os.environ


def test_init_precedence_explicit_then_langsmith_then_langchain():
    """Precedence is explicit > LANGSMITH_API_KEY > LANGCHAIN_API_KEY."""
    with _preserve_env():
        _set_env(
            LANGCHAIN_API_KEY=_ENV_LANGCHAIN,
            LANGSMITH_API_KEY=_ENV_LANGSMITH,
        )
        assert LangChainHubFetcher(api_key=_EXPLICIT_SHORT).api_key == _EXPLICIT_SHORT
        assert LangChainHubFetcher().api_key == _ENV_LANGSMITH

        _set_env(LANGSMITH_API_KEY=None)
        assert LangChainHubFetcher().api_key == _ENV_LANGCHAIN


def test_init_missing_api_key():
    """Initialization fails when no API key is available."""
    with _preserve_env():
        _set_env(LANGCHAIN_API_KEY=None, LANGSMITH_API_KEY=None)
        try:
            LangChainHubFetcher()
            assert False, "Should have raised ValueError"
        except ValueError as e:
            assert "LANGSMITH_API_KEY not set" in str(e)


def test_fetch_by_handles_public_success_restores_env():
    """Default fetch is public, hides credentials during pull, restores env."""
    with _preserve_env():
        _set_env(
            LANGCHAIN_API_KEY=_PRE_LANGCHAIN,
            LANGSMITH_API_KEY=_PRE_LANGSMITH,
        )
        hub = _FakeHub(record_env=True)
        fetcher = LangChainHubFetcher()
        with _fake_langchain_classic(hub):
            results = fetcher.fetch_by_handles(["hwchase17/react"])

        assert len(results) == 1
        assert results[0]["handle"] == "hwchase17/react"
        assert results[0]["template"] == "Template for hwchase17/react"
        assert hub.calls == [("hwchase17/react", {})]
        assert hub.seen_env == [
            {"LANGCHAIN_API_KEY": None, "LANGSMITH_API_KEY": None}
        ]
        assert os.environ["LANGCHAIN_API_KEY"] == _PRE_LANGCHAIN
        assert os.environ["LANGSMITH_API_KEY"] == _PRE_LANGSMITH


def test_fetch_by_handles_public_preserves_absent_env():
    """Public fetch leaves previously absent env vars absent afterwards."""
    with _preserve_env():
        _set_env(LANGCHAIN_API_KEY=None, LANGSMITH_API_KEY=None)
        hub = _FakeHub(record_env=True)
        fetcher = LangChainHubFetcher(api_key=_EXPLICIT_SHORT)
        with _fake_langchain_classic(hub):
            fetcher.fetch_by_handles(["hwchase17/react"])

        assert "LANGCHAIN_API_KEY" not in os.environ
        assert "LANGSMITH_API_KEY" not in os.environ


def test_fetch_by_handles_authenticated_opt_in_passes_explicit_key():
    """Authenticated opt-in passes explicit api_key without env mutation."""
    with _preserve_env():
        _set_env(
            LANGCHAIN_API_KEY=_PRE_LANGCHAIN,
            LANGSMITH_API_KEY=_PRE_LANGSMITH,
        )
        hub = _FakeHub(record_env=True)
        fetcher = LangChainHubFetcher(api_key=_EXPLICIT_KEY)
        with _fake_langchain_classic(hub):
            results = fetcher.fetch_by_handles(
                ["hwchase17/react"], authenticated=True
            )

        assert len(results) == 1
        assert hub.calls == [("hwchase17/react", {"api_key": _EXPLICIT_KEY})]
        assert hub.seen_env == [
            {
                "LANGCHAIN_API_KEY": _PRE_LANGCHAIN,
                "LANGSMITH_API_KEY": _PRE_LANGSMITH,
            }
        ]
        assert os.environ["LANGCHAIN_API_KEY"] == _PRE_LANGCHAIN
        assert os.environ["LANGSMITH_API_KEY"] == _PRE_LANGSMITH


def test_fetch_by_handles_failure_continues_and_restores_env():
    """A failing handle is skipped and env is restored after the exception."""
    with _preserve_env():
        _set_env(
            LANGCHAIN_API_KEY=_PRE_LANGCHAIN,
            LANGSMITH_API_KEY=_PRE_LANGSMITH,
        )
        hub = _FakeHub(failing_handles=("bad/handle",))
        fetcher = LangChainHubFetcher()
        with _fake_langchain_classic(hub):
            results = fetcher.fetch_by_handles(
                ["bad/handle", "good/handle"]
            )

        assert [item["handle"] for item in results] == ["good/handle"]
        assert len(hub.calls) == 2
        assert os.environ["LANGCHAIN_API_KEY"] == _PRE_LANGCHAIN
        assert os.environ["LANGSMITH_API_KEY"] == _PRE_LANGSMITH


def test_to_candidates_file_basic():
    """Test to_candidates_file without converter."""
    fetcher = LangChainHubFetcher(api_key="test_key")
    fetched = [
        {
            "handle": "test/handle1",
            "name": "Test Prompt 1",
            "template": "You are a helpful assistant.",
            "tags": ["agent", "react"],
        },
        {
            "handle": "test/handle2",
            "name": "Test Prompt 2",
            "template": "Answer the question.",
            "tags": ["qa"],
        },
    ]

    result = fetcher.to_candidates_file(fetched)

    assert "metadata" in result
    assert "candidates" in result
    assert result["metadata"]["total_fetched"] == 2
    assert result["metadata"]["handles"] == ["test/handle1", "test/handle2"]
    assert "fetched_at" in result["metadata"]
    assert len(result["candidates"]) == 2
    assert result["candidates"][0]["handle"] == "test/handle1"
    assert result["candidates"][1]["handle"] == "test/handle2"


def test_to_candidates_file_with_converter():
    """Test to_candidates_file with FormatConverter."""

    class MockConverter:
        def to_dspy_format(self, prompt_data):
            return {
                "inputs": {"question": "What is the task?"},
                "outputs": {"answer": "The answer"},
                "metadata": {"source": prompt_data["handle"]},
            }

    fetcher = LangChainHubFetcher(api_key="test_key")
    fetched = [
        {
            "handle": "test/handle1",
            "name": "Test Prompt",
            "template": "You are a helpful assistant.",
            "tags": ["agent"],
        }
    ]

    converter = MockConverter()
    result = fetcher.to_candidates_file(fetched, converter)

    assert "converted" in result["candidates"][0]
    assert result["candidates"][0]["converted"]["inputs"]["question"] == "What is the task?"
    assert result["candidates"][0]["converted"]["metadata"]["source"] == "test/handle1"


def test_to_candidates_file_structure():
    """Test that output structure matches specification."""
    fetcher = LangChainHubFetcher(api_key="test_key")
    fetched = [
        {
            "handle": "test/handle",
            "name": "Test",
            "template": "Template text",
            "tags": ["tag1"],
        }
    ]

    result = fetcher.to_candidates_file(fetched)

    assert "fetched_at" in result["metadata"]
    assert "total_fetched" in result["metadata"]
    assert "handles" in result["metadata"]

    candidate = result["candidates"][0]
    assert "handle" in candidate
    assert "name" in candidate
    assert "template" in candidate


if __name__ == "__main__":
    print("=" * 60)
    print("Running LangChainHubFetcher tests")
    print("=" * 60)

    try:
        test_init_with_api_key_preserves_env()
        test_init_with_api_key_keeps_absent_env_absent()
        test_init_precedence_explicit_then_langsmith_then_langchain()
        test_init_missing_api_key()
        test_fetch_by_handles_public_success_restores_env()
        test_fetch_by_handles_public_preserves_absent_env()
        test_fetch_by_handles_authenticated_opt_in_passes_explicit_key()
        test_fetch_by_handles_failure_continues_and_restores_env()
        test_to_candidates_file_basic()
        test_to_candidates_file_with_converter()
        test_to_candidates_file_structure()

        print("\n" + "=" * 60)
        print("All tests passed!")
        print("=" * 60)
    except AssertionError as e:
        print(f"\n✗ Test failed: {e}")
        sys.exit(1)
    except Exception as e:
        print(f"\n✗ Unexpected error: {e}")
        import traceback

        traceback.print_exc()
        sys.exit(1)
