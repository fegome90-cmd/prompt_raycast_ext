#!/usr/bin/env python3
"""
A/B Test: Sonnet 4.5 vs DeepSeek Chat

Compares prompt improvement quality between:
- Anthropic Claude Sonnet 4.5
- DeepSeek Flash (canonical model name)

Usage:
    python scripts/eval/ab_test_sonnet_deepseek.py [--subset N]
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

# Add parent dir to path
sys.path.insert(0, str(Path(__file__).parent.parent))

import requests

# ============================================================================
# Data Models
# ============================================================================


class TestCase:
    def __init__(self, id: str, input: str, asserts: dict = None):
        self.id = id
        self.input = input
        self.asserts = asserts or {}


class ImprovementResult:
    def __init__(self, **kwargs):
        self.provider = kwargs.get("provider", "")
        self.model = kwargs.get("model", "")
        self.test_id = kwargs.get("test_id", "")
        self.input = kwargs.get("input", "")
        self.improved_prompt = kwargs.get("improved_prompt", "")
        self.role = kwargs.get("role", "")
        self.directive = kwargs.get("directive", "")
        self.framework = kwargs.get("framework", "")
        self.guardrails = kwargs.get("guardrails", [])
        self.reasoning = kwargs.get("reasoning", "")
        self.confidence = kwargs.get("confidence", 0.0)
        self.latency_ms = kwargs.get("latency_ms", 0.0)
        self.error = kwargs.get("error", "")


# ============================================================================
# Test Configuration
# ============================================================================

API_BASE = "http://localhost:8001"
ENV_PATH = Path(__file__).parent.parent.parent / ".env"
PM2_PROCESS_NAME = "raycast-ext-api"
RESTART_WAIT_SECONDS = 3
STARTUP_ERROR_MESSAGE = "Start and verify backend with 'make dev' before running A/B test"

# Captured lifecycle state for .env restoration
_original_env_bytes: bytes | None = None
_original_provider: str | None = None
_original_model: str | None = None
_last_written_digest: str | None = None


class BackendStateError(RuntimeError):
    """Backend is not running/healthy, so .env must not be mutated."""


class ProviderSwitchError(RuntimeError):
    """Failed to switch provider or verify /health after the switch."""


class EnvConcurrencyError(RuntimeError):
    """Refusing to write .env because it changed externally."""


class EnvRestorationError(RuntimeError):
    """Failed to restore the original .env and backend state."""


TEST_CASES = [
    TestCase(
        id="good-001",
        input="Documenta una función en TypeScript",
        asserts={"minFinalPromptLength": 50, "minConfidence": 0.7},
    ),
    TestCase(
        id="good-002",
        input="Escribe un hook de React para manejar formularios",
        asserts={"minFinalPromptLength": 50, "minConfidence": 0.75},
    ),
    TestCase(
        id="good-003",
        input="Crea un componente Button con variantes",
        asserts={"minFinalPromptLength": 50, "minConfidence": 0.8},
    ),
    TestCase(
        id="good-004",
        input="Implementa un debounce utility en JavaScript",
        asserts={"minFinalPromptLength": 50, "minConfidence": 0.7},
    ),
    TestCase(
        id="good-005",
        input="Diseña un schema de Zod para validar usuarios",
        asserts={"minFinalPromptLength": 50, "minConfidence": 0.75},
    ),
]


# ============================================================================
# State Guards, Atomic .env Writes & Provider Switching
# ============================================================================


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_env_atomic(data: bytes) -> None:
    """Atomically replace .env with mode 0600 using same-directory temp file."""
    env_path = Path(ENV_PATH)
    directory = env_path.parent
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{env_path.name}.",
        suffix=".tmp",
        dir=str(directory),
    )
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, env_path)
        try:
            dir_fd = os.open(directory, os.O_RDONLY)
        except OSError:
            dir_fd = None
        if dir_fd is not None:
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _check_pm2_online() -> tuple[bool, str]:
    """Confirm the canonical PM2 process exists and has status 'online'."""
    try:
        result = subprocess.run(
            ["pm2", "jlist"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"pm2 jlist failed to run: {exc}"
    if result.returncode != 0:
        return False, f"pm2 jlist exited {result.returncode}"
    try:
        processes = json.loads(result.stdout)
    except (TypeError, json.JSONDecodeError) as exc:
        return False, f"pm2 jlist returned invalid JSON: {exc}"
    if not isinstance(processes, list):
        return False, "pm2 jlist payload is not a list"
    for process in processes:
        if isinstance(process, dict) and process.get("name") == PM2_PROCESS_NAME:
            pm2_env = process.get("pm2_env")
            status = (
                pm2_env.get("status")
                if isinstance(pm2_env, dict) and "status" in pm2_env
                else process.get("status")
            )
            if status == "online":
                return True, "online"
            return False, f"{PM2_PROCESS_NAME} status is {status!r}"
    return False, f"{PM2_PROCESS_NAME} not found in pm2 jlist"


def _check_health(
    *,
    provider: str | None = None,
    model: str | None = None,
    require_provider_model: bool = False,
) -> tuple[bool, dict | str]:
    """Verify /health returns configured DSPy with expected provider/model."""
    try:
        resp = requests.get(f"{API_BASE}/health", timeout=5)
    except Exception as exc:
        return False, f"health request failed: {exc}"
    status_code = getattr(resp, "status_code", None)
    if not isinstance(status_code, int):
        status_code = getattr(resp, "status", None)
    if status_code != 200:
        return False, f"health returned HTTP {status_code}"
    try:
        data = resp.json()
    except Exception as exc:
        return False, f"health returned invalid JSON: {exc}"
    if not isinstance(data, dict):
        return False, "health payload is not a JSON object"
    if data.get("dspy_configured") is not True:
        return False, f"dspy_configured is {data.get('dspy_configured')!r}"
    health_provider = data.get("provider")
    health_model = data.get("model")
    if require_provider_model:
        if not isinstance(health_provider, str) or not health_provider:
            return False, "health payload missing provider"
        if not isinstance(health_model, str) or not health_model:
            return False, "health payload missing model"
    if provider is not None and health_provider != provider:
        return False, (
            f"provider mismatch: expected {provider!r}, got {health_provider!r}"
        )
    if model is not None and health_model != model:
        return False, f"model mismatch: expected {model!r}, got {health_model!r}"
    return True, data


def capture_initial_state() -> dict:
    """Verify backend is online/healthy and capture raw .env bytes.

    Fails closed without modifying .env when the backend is stopped,
    indeterminate, or degraded/unconfigured.
    """
    global _original_env_bytes, _original_provider, _original_model
    global _last_written_digest

    pm2_ok, pm2_detail = _check_pm2_online()
    health_ok, health_detail = _check_health(require_provider_model=True)

    if not pm2_ok or not health_ok:
        details = []
        if not pm2_ok:
            details.append(f"PM2: {pm2_detail}")
        if not health_ok:
            details.append(f"/health: {health_detail}")
        raise BackendStateError(
            f"{STARTUP_ERROR_MESSAGE} ({'; '.join(details)})"
        )

    assert isinstance(health_detail, dict)
    original_provider = health_detail.get("provider")
    original_model = health_detail.get("model")
    if (
        not isinstance(original_provider, str)
        or not original_provider
        or not isinstance(original_model, str)
        or not original_model
    ):
        raise BackendStateError(
            f"{STARTUP_ERROR_MESSAGE} (/health: missing provider or model)"
        )

    env_path = Path(ENV_PATH)
    try:
        raw_bytes = env_path.read_bytes()
    except OSError as exc:
        raise BackendStateError(f"Cannot read .env: {exc}") from exc

    _original_env_bytes = raw_bytes
    _original_provider = original_provider
    _original_model = original_model
    digest = _sha256_bytes(raw_bytes)
    _last_written_digest = digest
    return {
        "provider": original_provider,
        "model": original_model,
        "orig_digest": digest,
    }


def switch_provider(provider: str, model: str) -> bool:
    """Switch backend provider by updating .env atomically and restarting.

    Raises:
        EnvConcurrencyError: .env changed externally since the last write.
        ValueError: LLM_PROVIDER= or LLM_MODEL= is missing from .env.
        ProviderSwitchError: make restart or /health verification failed.
    """
    global _last_written_digest

    if _last_written_digest is None:
        raise ProviderSwitchError(
            "Initial backend state not captured; refusing to modify .env"
        )

    env_path = Path(ENV_PATH)
    current_bytes = env_path.read_bytes()
    current_digest = _sha256_bytes(current_bytes)
    if current_digest != _last_written_digest:
        raise EnvConcurrencyError(
            "Refusing to modify .env: file changed externally since last verified write"
        )

    text = current_bytes.decode("utf-8")
    lines = text.splitlines(keepends=True)
    found_provider = False
    found_model = False
    new_lines = []
    for line in lines:
        stripped = line.rstrip("\r\n")
        ending = line[len(stripped):] or "\n"
        if stripped.startswith("LLM_PROVIDER="):
            new_lines.append(f"LLM_PROVIDER={provider}{ending}")
            found_provider = True
        elif stripped.startswith("LLM_MODEL="):
            new_lines.append(f"LLM_MODEL={model}{ending}")
            found_model = True
        else:
            new_lines.append(line)

    missing = []
    if not found_provider:
        missing.append("LLM_PROVIDER=")
    if not found_model:
        missing.append("LLM_MODEL=")
    if missing:
        raise ValueError(
            f"Cannot switch provider: missing {', '.join(missing)} in {env_path}"
        )

    new_bytes = "".join(new_lines).encode("utf-8")
    _write_env_atomic(new_bytes)
    _last_written_digest = _sha256_bytes(new_bytes)

    print(f"  → Switching to {provider}/{model}...")
    try:
        result = subprocess.run(["make", "restart"], capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProviderSwitchError(f"make restart failed: {exc}") from exc
    if result.returncode != 0:
        raise ProviderSwitchError(
            f"make restart failed with exit code {result.returncode}"
        )

    time.sleep(RESTART_WAIT_SECONDS)

    health_ok, health_detail = _check_health(
        provider=provider,
        model=model,
    )
    if not health_ok:
        raise ProviderSwitchError(
            f"Health check failed after switching to {provider}/{model}: {health_detail}"
        )

    print(f"  ✓ Switched to {provider}/{model}")
    return True


def restore_initial_env() -> None:
    """Restore exact original .env bytes, restart, and verify /health."""
    global _last_written_digest

    if (
        _original_env_bytes is None
        or _original_provider is None
        or _original_model is None
    ):
        raise EnvRestorationError(
            "Original .env/backend state was not captured; cannot restore"
        )

    env_path = Path(ENV_PATH)
    try:
        current_bytes = env_path.read_bytes()
    except OSError as exc:
        raise EnvRestorationError(f"Failed to read .env before restore: {exc}") from exc

    current_digest = _sha256_bytes(current_bytes)
    if _last_written_digest is None or current_digest != _last_written_digest:
        raise EnvRestorationError(
            "Refusing to restore .env: file changed externally after last verified write"
        )

    try:
        _write_env_atomic(_original_env_bytes)
        _last_written_digest = _sha256_bytes(_original_env_bytes)
        result = subprocess.run(["make", "restart"], capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise EnvRestorationError(
            f"Failed to restore .env or restart backend: {exc}"
        ) from exc

    if result.returncode != 0:
        raise EnvRestorationError(
            f"make restart failed during .env restoration (exit code {result.returncode})"
        )

    time.sleep(RESTART_WAIT_SECONDS)

    health_ok, health_detail = _check_health(
        provider=_original_provider,
        model=_original_model,
    )
    if not health_ok:
        raise EnvRestorationError(
            "Backend health verification failed after restoration: "
            f"{health_detail}"
        )

    print(f"  ✓ Restored original provider {_original_provider}/{_original_model}")


# ============================================================================
# API Client
# ============================================================================


def improve_prompt(idea: str, context: str = "") -> dict:
    """Call DSPy backend to improve prompt."""
    payload = {"idea": idea, "context": context}

    start = time.time()
    try:
        resp = requests.post(f"{API_BASE}/api/v1/improve-prompt", json=payload, timeout=30)
        latency_ms = (time.time() - start) * 1000

        if resp.ok:
            data = resp.json()
            data["latency_ms"] = latency_ms
            return data
        else:
            return {"error": f"HTTP {resp.status}: {resp.text}", "latency_ms": latency_ms}
    except Exception as e:
        latency_ms = (time.time() - start) * 1000
        return {"error": str(e), "latency_ms": latency_ms}


# ============================================================================
# Quality Evaluation
# ============================================================================


def evaluate_quality(result: dict, test_case: TestCase) -> dict[str, bool]:
    """Evaluate quality gates for a result."""
    gates = {
        "json_valid": True,
        "confidence_ok": False,
        "min_length_ok": False,
        "has_structure": False,
        "no_ai_speak": False,
    }

    if "error" in result:
        return gates

    improved_prompt = result.get("improved_prompt", "")
    confidence = result.get("confidence", 0.0)

    gates["confidence_ok"] = confidence >= test_case.asserts.get("minConfidence", 0.7)

    min_length = test_case.asserts.get("minFinalPromptLength", 50)
    gates["min_length_ok"] = len(improved_prompt) >= min_length

    has_role = bool(result.get("role"))
    has_directive = bool(result.get("directive"))
    has_framework = bool(result.get("framework"))
    gates["has_structure"] = has_role and has_directive and has_framework

    ai_speak_phrases = ["as an ai", "as a language model", "hard rules", "output rules"]
    improved_lower = improved_prompt.lower()
    gates["no_ai_speak"] = not any(phrase in improved_lower for phrase in ai_speak_phrases)

    return gates


# ============================================================================
# Main Test Runner
# ============================================================================


def run_ab_test(subset: int = 5) -> dict[str, list[ImprovementResult]]:
    """Run A/B test between Sonnet 4.5 and DeepSeek."""
    results = {"sonnet": [], "deepseek": []}
    test_cases = TEST_CASES[:subset]

    capture_initial_state()
    benchmark_error: BaseException | None = None
    try:
        # Test Sonnet 4.5
        print("\n" + "=" * 60)
        print("Testing: Claude Sonnet 4.5")
        print("=" * 60)

        if not switch_provider("anthropic", "claude-sonnet-4-5-20250929"):
            return results

        for tc in test_cases:
            print(f"\n[{tc.id}] {tc.input[:50]}...")
            result_data = improve_prompt(tc.input)

            result = ImprovementResult(
                provider="anthropic",
                model="claude-sonnet-4-5-20250929",
                test_id=tc.id,
                input=tc.input,
                improved_prompt=result_data.get("improved_prompt", ""),
                role=result_data.get("role", ""),
                directive=result_data.get("directive", ""),
                framework=result_data.get("framework", ""),
                guardrails=result_data.get("guardrails", []),
                reasoning=result_data.get("reasoning", ""),
                confidence=result_data.get("confidence", 0.0),
                latency_ms=result_data.get("latency_ms", 0.0),
                error=result_data.get("error", ""),
            )

            gates = evaluate_quality(result_data, tc)

            print(f"  Confidence: {result.confidence:.2f} {'✓' if gates['confidence_ok'] else '✗'}")
            print(
                f"  Length: {len(result.improved_prompt)} chars {'✓' if gates['min_length_ok'] else '✗'}"
            )
            print(f"  Structure: {'✓' if gates['has_structure'] else '✗'}")
            print(f"  No AI speak: {'✓' if gates['no_ai_speak'] else '✗'}")
            print(f"  Latency: {result.latency_ms:.0f}ms")

            results["sonnet"].append(result)

        # Test DeepSeek
        print("\n" + "=" * 60)
        print("Testing: DeepSeek Flash")
        print("=" * 60)

        if not switch_provider("deepseek", "deepseek-flash"):
            return results

        for tc in test_cases:
            print(f"\n[{tc.id}] {tc.input[:50]}...")
            result_data = improve_prompt(tc.input)

            result = ImprovementResult(
                provider="deepseek",
                model="deepseek-flash",
                test_id=tc.id,
                input=tc.input,
                improved_prompt=result_data.get("improved_prompt", ""),
                role=result_data.get("role", ""),
                directive=result_data.get("directive", ""),
                framework=result_data.get("framework", ""),
                guardrails=result_data.get("guardrails", []),
                reasoning=result_data.get("reasoning", ""),
                confidence=result_data.get("confidence", 0.0),
                latency_ms=result_data.get("latency_ms", 0.0),
                error=result_data.get("error", ""),
            )

            gates = evaluate_quality(result_data, tc)

            print(f"  Confidence: {result.confidence:.2f} {'✓' if gates['confidence_ok'] else '✗'}")
            print(
                f"  Length: {len(result.improved_prompt)} chars {'✓' if gates['min_length_ok'] else '✗'}"
            )
            print(f"  Structure: {'✓' if gates['has_structure'] else '✗'}")
            print(f"  No AI speak: {'✓' if gates['no_ai_speak'] else '✗'}")
            print(f"  Latency: {result.latency_ms:.0f}ms")

            results["deepseek"].append(result)

        return results
    except BaseException as exc:
        benchmark_error = exc
        raise
    finally:
        try:
            restore_initial_env()
        except EnvRestorationError as restore_exc:
            if benchmark_error is not None:
                raise EnvRestorationError(
                    f"{restore_exc}; original benchmark error was "
                    f"{type(benchmark_error).__name__}: {benchmark_error}"
                ) from benchmark_error
            raise


# ============================================================================
# Summary & Reporting
# ============================================================================


def print_summary(results: dict[str, list[ImprovementResult]]):
    """Print A/B test summary."""
    print("\n" + "=" * 60)
    print("A/B TEST SUMMARY")
    print("=" * 60)

    for provider_name, provider_results in results.items():
        if not provider_results:
            continue

        print(f"\n{provider_name.upper()}:")
        avg_confidence = sum(r.confidence for r in provider_results) / len(provider_results)
        avg_latency = sum(r.latency_ms for r in provider_results) / len(provider_results)
        avg_length = sum(len(r.improved_prompt) for r in provider_results) / len(provider_results)

        pass_confidence = sum(1 for r in provider_results if r.confidence >= 0.7) / len(
            provider_results
        )
        pass_length = sum(1 for r in provider_results if len(r.improved_prompt) >= 50) / len(
            provider_results
        )
        pass_structure = sum(
            1 for r in provider_results if r.role and r.directive and r.framework
        ) / len(provider_results)

        print(f"  Avg Confidence: {avg_confidence:.2f} ({pass_confidence * 100:.0f}% pass)")
        print(f"  Avg Length: {avg_length:.0f} chars ({pass_length * 100:.0f}% pass)")
        print(f"  Structure: {pass_structure * 100:.0f}% pass")
        print(f"  Avg Latency: {avg_latency:.0f}ms")

    # Comparison
    if len(results["sonnet"]) > 0 and len(results["deepseek"]) > 0:
        print("\n" + "-" * 60)
        print("COMPARISON:")
        sonnet_conf = sum(r.confidence for r in results["sonnet"]) / len(results["sonnet"])
        deepseek_conf = sum(r.confidence for r in results["deepseek"]) / len(results["deepseek"])
        sonnet_lat = sum(r.latency_ms for r in results["sonnet"]) / len(results["sonnet"])
        deepseek_lat = sum(r.latency_ms for r in results["deepseek"]) / len(results["deepseek"])
        print(f"  Confidence: Sonnet {sonnet_conf:.2f} vs DeepSeek {deepseek_conf:.2f}")
        print(f"  Latency: Sonnet {sonnet_lat:.0f}ms vs DeepSeek {deepseek_lat:.0f}ms")


def save_results(results: dict[str, list[ImprovementResult]]):
    """Save results to JSON file."""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_path = Path(__file__).parent / f"ab_test_sonnet_deepseek_{timestamp}.json"

    def to_dict(r):
        return {
            "provider": r.provider,
            "model": r.model,
            "test_id": r.test_id,
            "input": r.input,
            "improved_prompt": r.improved_prompt,
            "role": r.role,
            "directive": r.directive,
            "framework": r.framework,
            "guardrails": r.guardrails,
            "reasoning": r.reasoning,
            "confidence": r.confidence,
            "latency_ms": r.latency_ms,
            "error": r.error,
        }

    output_data = {
        "timestamp": timestamp,
        "sonnet": [to_dict(r) for r in results["sonnet"]],
        "deepseek": [to_dict(r) for r in results["deepseek"]],
    }

    with open(output_path, "w") as f:
        json.dump(output_data, f, indent=2)

    print(f"\n✓ Results saved to: {output_path}")


# ============================================================================
# CLI
# ============================================================================


def main() -> int:
    parser = argparse.ArgumentParser(description="A/B Test: Sonnet 4.5 vs DeepSeek")
    parser.add_argument("--subset", type=int, default=5, help="Number of test cases (default: 5)")
    args = parser.parse_args()

    print("A/B Test: Claude Sonnet 4.5 vs DeepSeek Flash")
    print(f"Test Cases: {args.subset}")

    try:
        results = run_ab_test(subset=args.subset)
    except (BackendStateError, EnvRestorationError) as exc:
        print(f"✗ {exc}")
        return 1

    print_summary(results)
    save_results(results)
    print("✓ Done!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
