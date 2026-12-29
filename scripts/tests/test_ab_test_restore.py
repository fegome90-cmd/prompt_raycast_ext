"""Offline lifecycle tests for scripts/eval/ab_test_sonnet_deepseek.py."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.eval import ab_test_sonnet_deepseek as ab

ORIGINAL_PROVIDER = "anthropic"
ORIGINAL_MODEL = "claude-sonnet-4-5-20250929"
ORIGINAL_ENV_BYTES = (
    b"LLM_PROVIDER=anthropic\r\n"
    b"LLM_MODEL=claude-sonnet-4-5-20250929\r\n"
    b"# synthetic fixture only  \n"
    b"ANTHROPIC_API_KEY=synthetic-anthropic-not-a-secret\r\n"
    b"DEEPSEEK_API_KEY=synthetic-deepseek-not-a-secret"
)


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.ok = 200 <= status_code < 400

    def json(self):
        return self._payload


class BackendHarness:
    def __init__(self, env_path: Path):
        self.env_path = env_path
        self.provider = ORIGINAL_PROVIDER
        self.model = ORIGINAL_MODEL
        self.dspy_configured = True
        self.pm2_payload = [
            {"name": "raycast-ext-api", "pm2_env": {"status": "online"}}
        ]
        self.pm2_returncode = 0
        self.health_exception = None
        self.health_status = 200
        self.health_payload_mutator = None
        self.make_restart_returncodes = []
        self.make_restart_default = 0
        self.restart_calls = []
        self.restart_observed = []
        self.get_calls = []
        self.post_calls = []
        self.other_subprocess_calls = []

    def _parse_env(self):
        provider = None
        model = None
        for line in self.env_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("LLM_PROVIDER="):
                provider = line.split("=", 1)[1]
            elif line.startswith("LLM_MODEL="):
                model = line.split("=", 1)[1]
        return provider, model

    def fake_run(self, cmd, *args, **kwargs):
        cmd_list = list(cmd)
        if cmd_list[:2] == ["pm2", "jlist"]:
            stdout = json.dumps(self.pm2_payload) if self.pm2_returncode == 0 else ""
            return subprocess.CompletedProcess(
                cmd_list, self.pm2_returncode, stdout=stdout, stderr=""
            )
        if cmd_list[:2] == ["make", "restart"]:
            index = len(self.restart_calls)
            self.restart_calls.append(cmd_list)
            provider, model = self._parse_env()
            if self.make_restart_returncodes:
                returncode = self.make_restart_returncodes.pop(0)
            else:
                returncode = self.make_restart_default
            if returncode == 0:
                self.provider = provider
                self.model = model
            self.restart_observed.append(
                {
                    "index": index,
                    "provider": provider,
                    "model": model,
                    "returncode": returncode,
                }
            )
            return subprocess.CompletedProcess(
                cmd_list, returncode, stdout="", stderr=""
            )
        self.other_subprocess_calls.append(cmd_list)
        raise AssertionError(f"Unexpected subprocess call: {cmd_list}")

    def fake_get(self, url, *args, **kwargs):
        self.get_calls.append(url)
        assert url.endswith("/health"), f"Unexpected GET {url}"
        if self.health_exception is not None:
            raise self.health_exception
        if self.health_status != 200:
            return FakeResponse(self.health_status, {"detail": "unhealthy"})
        payload = {
            "status": "healthy",
            "provider": self.provider,
            "model": self.model,
            "dspy_configured": self.dspy_configured,
        }
        if self.health_payload_mutator is not None:
            payload = self.health_payload_mutator(payload, self)
        return FakeResponse(200, payload)

    def fake_post(self, url, *args, **kwargs):
        self.post_calls.append({"url": url, "kwargs": kwargs})
        return FakeResponse(
            200,
            {
                "improved_prompt": "A sufficiently long improved prompt " * 4,
                "role": "engineer",
                "directive": "do it",
                "framework": "structured",
                "guardrails": ["guard"],
                "reasoning": "because",
                "confidence": 0.9,
            },
        )


def _env_snapshot(env_path: Path):
    st = env_path.stat()
    return env_path.read_bytes(), st.st_mtime_ns


@pytest.fixture
def harness(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_bytes(ORIGINAL_ENV_BYTES)
    os.chmod(env_path, 0o644)

    monkeypatch.setattr(ab, "ENV_PATH", env_path)
    monkeypatch.setattr(ab, "API_BASE", "http://127.0.0.1:8001")
    monkeypatch.setattr(ab, "RESTART_WAIT_SECONDS", 0)
    monkeypatch.setattr(ab, "_original_env_bytes", None)
    monkeypatch.setattr(ab, "_original_provider", None)
    monkeypatch.setattr(ab, "_original_model", None)
    monkeypatch.setattr(ab, "_last_written_digest", None)

    backend = BackendHarness(env_path)
    monkeypatch.setattr(ab.requests, "get", backend.fake_get)
    monkeypatch.setattr(ab.requests, "post", backend.fake_post)
    monkeypatch.setattr(ab.subprocess, "run", backend.fake_run)
    return backend


def test_initially_stopped_backend_rejected_before_touching_env(harness):
    harness.pm2_payload = [
        {"name": "raycast-ext-api", "pm2_env": {"status": "stopped"}}
    ]
    harness.health_exception = requests.ConnectionError("synthetic connection refused")
    before_bytes, before_mtime = _env_snapshot(harness.env_path)

    with pytest.raises(ab.BackendStateError) as exc_info:
        ab.run_ab_test(subset=0)

    assert ab.STARTUP_ERROR_MESSAGE in str(exc_info.value)
    assert (
        "Start and verify backend with 'make dev' before running A/B test"
        in str(exc_info.value)
    )
    assert harness.env_path.read_bytes() == before_bytes
    assert harness.env_path.stat().st_mtime_ns == before_mtime
    assert harness.restart_calls == []


def test_indeterminate_backend_health_failure_rejected_before_touching_env(harness):
    harness.health_exception = requests.Timeout("synthetic timeout")
    before_bytes, before_mtime = _env_snapshot(harness.env_path)

    with pytest.raises(ab.BackendStateError) as exc_info:
        ab.run_ab_test(subset=0)

    assert ab.STARTUP_ERROR_MESSAGE in str(exc_info.value)
    assert harness.env_path.read_bytes() == before_bytes
    assert harness.env_path.stat().st_mtime_ns == before_mtime
    assert harness.restart_calls == []


def test_degraded_unconfigured_backend_rejected_before_touching_env(harness):
    harness.dspy_configured = False
    before_bytes, before_mtime = _env_snapshot(harness.env_path)

    with pytest.raises(ab.BackendStateError) as exc_info:
        ab.run_ab_test(subset=0)

    assert ab.STARTUP_ERROR_MESSAGE in str(exc_info.value)
    assert "dspy_configured" in str(exc_info.value)
    assert harness.env_path.read_bytes() == before_bytes
    assert harness.env_path.stat().st_mtime_ns == before_mtime
    assert harness.restart_calls == []


def test_healthy_backend_switches_and_restores_original_bytes(harness):
    before_bytes, _ = _env_snapshot(harness.env_path)

    results = ab.run_ab_test(subset=0)

    assert results == {"sonnet": [], "deepseek": []}
    assert len(harness.restart_calls) == 3
    assert [item["provider"] for item in harness.restart_observed] == [
        ORIGINAL_PROVIDER,
        "deepseek",
        ORIGINAL_PROVIDER,
    ]
    assert [item["model"] for item in harness.restart_observed] == [
        ORIGINAL_MODEL,
        "deepseek-flash",
        ORIGINAL_MODEL,
    ]
    assert harness.env_path.read_bytes() == before_bytes
    assert stat.S_IMODE(harness.env_path.stat().st_mode) == 0o600
    assert ab._last_written_digest == ab._sha256_bytes(before_bytes)
    assert ab._original_provider == ORIGINAL_PROVIDER
    assert ab._original_model == ORIGINAL_MODEL


def test_canonical_deepseek_flash_result_label(harness):
    results = ab.run_ab_test(subset=1)

    assert len(results["sonnet"]) == 1
    assert len(results["deepseek"]) == 1
    assert results["deepseek"][0].model == "deepseek-flash"
    assert results["sonnet"][0].model == "claude-sonnet-4-5-20250929"
    assert [item["model"] for item in harness.restart_observed] == [
        ORIGINAL_MODEL,
        "deepseek-flash",
        ORIGINAL_MODEL,
    ]
    assert harness.env_path.read_bytes() == ORIGINAL_ENV_BYTES
    assert stat.S_IMODE(harness.env_path.stat().st_mode) == 0o600


def test_mid_run_exception_restores_original_env(harness, monkeypatch):
    original_improve = ab.improve_prompt
    calls = {"count": 0}

    def flaky_improve(idea, context=""):
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("synthetic benchmark failure")
        return original_improve(idea, context)

    monkeypatch.setattr(ab, "improve_prompt", flaky_improve)

    with pytest.raises(RuntimeError, match="synthetic benchmark failure"):
        ab.run_ab_test(subset=1)

    assert len(harness.restart_calls) == 3
    assert harness.restart_observed[-1]["provider"] == ORIGINAL_PROVIDER
    assert harness.restart_observed[-1]["model"] == ORIGINAL_MODEL
    assert harness.env_path.read_bytes() == ORIGINAL_ENV_BYTES
    assert stat.S_IMODE(harness.env_path.stat().st_mode) == 0o600
    assert calls["count"] == 2


def test_intervening_external_env_edit_aborts_without_overwrite(harness):
    ab.capture_initial_state()
    external_bytes = ORIGINAL_ENV_BYTES + b"\n# external edit\n"
    harness.env_path.write_bytes(external_bytes)

    with pytest.raises(ab.EnvConcurrencyError):
        ab.switch_provider("deepseek", "deepseek-flash")

    assert harness.env_path.read_bytes() == external_bytes
    assert harness.restart_calls == []

    with pytest.raises(ab.EnvRestorationError):
        ab.restore_initial_env()

    assert harness.env_path.read_bytes() == external_bytes
    assert harness.restart_calls == []


def test_restoration_make_restart_failure_raises_env_restoration_error(harness):
    harness.make_restart_returncodes = [0, 0, 1]

    with pytest.raises(ab.EnvRestorationError) as exc_info:
        ab.run_ab_test(subset=0)

    assert "make restart failed during .env restoration" in str(exc_info.value)
    assert len(harness.restart_calls) == 3
    assert harness.env_path.read_bytes() == ORIGINAL_ENV_BYTES


def test_restoration_health_failure_raises_env_restoration_error(harness):
    def mutate_after_restore(payload, backend):
        if len(backend.restart_calls) >= 3:
            payload = dict(payload)
            payload["model"] = "wrong-model"
        return payload

    harness.health_payload_mutator = mutate_after_restore

    with pytest.raises(ab.EnvRestorationError) as exc_info:
        ab.run_ab_test(subset=0)

    assert "health verification failed after restoration" in str(exc_info.value).lower()
    assert harness.env_path.read_bytes() == ORIGINAL_ENV_BYTES


def test_restoration_failure_does_not_silently_mask_benchmark_error(
    harness, monkeypatch
):
    harness.make_restart_returncodes = [0, 0, 1]
    original_improve = ab.improve_prompt
    calls = {"count": 0}

    def flaky_improve(idea, context=""):
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("synthetic benchmark failure")
        return original_improve(idea, context)

    monkeypatch.setattr(ab, "improve_prompt", flaky_improve)

    with pytest.raises(ab.EnvRestorationError) as exc_info:
        ab.run_ab_test(subset=1)

    error = exc_info.value
    assert isinstance(error.__cause__, RuntimeError)
    assert "synthetic benchmark failure" in str(error.__cause__)
    assert "synthetic benchmark failure" in str(error)
    assert len(harness.restart_calls) == 3
    assert harness.env_path.read_bytes() == ORIGINAL_ENV_BYTES


def test_nonzero_make_restart_during_switch_fails_loudly(harness):
    harness.make_restart_default = 7
    ab.capture_initial_state()

    with pytest.raises(ab.ProviderSwitchError, match="exit code 7"):
        ab.switch_provider("deepseek", "deepseek-flash")

    assert harness.restart_calls == [["make", "restart"]]
    assert len(harness.get_calls) == 1


def test_health_check_requires_provider_and_model_equality(harness):
    harness.provider = "deepseek"
    harness.model = "wrong-model"
    ok, detail = ab._check_health(provider="deepseek", model="deepseek-flash")
    assert not ok
    assert "model mismatch" in detail

    harness.provider = "wrong-provider"
    harness.model = "deepseek-flash"
    ok, detail = ab._check_health(provider="deepseek", model="deepseek-flash")
    assert not ok
    assert "provider mismatch" in detail

    harness.provider = "deepseek"
    harness.model = "deepseek-flash"
    ok, detail = ab._check_health(provider="deepseek", model="deepseek-flash")
    assert ok is True
    assert isinstance(detail, dict)

    harness.dspy_configured = False
    ok, detail = ab._check_health(provider="deepseek", model="deepseek-flash")
    assert not ok
    assert "dspy_configured" in detail
