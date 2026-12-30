"""Compatibility tests for the Python 3.11-3.14 dependency upgrade batch.

Exercises the four upgraded transitive dependencies: filelock 4.7.0,
pillow 13.0.0, orjson 3.11.6, and diskcache 5.6.4.

Residual-risk notes:
- ``diskcache`` 5.6.4 is a scanner-range bump ONLY; pickle deserialization
  remains at ``diskcache/core.py:177,282,284``. The isolated ``tmp_path``
  tests below validate functional compatibility only; they do NOT mitigate
  the deployed production-cache pickle deserialization risk.
- ``pillow`` 13.0.0 still carries residual advisory GHSA-rr9w-vmjp-9cg9.
- ``orjson`` 3.11.6 still carries residual advisories GHSA-xx49-6mph-j9xm,
  GHSA-8w9h-qcf8-jg86, and GHSA-x24-6cph-g679.
"""

from __future__ import annotations

import base64
import errno
import fcntl
import hashlib
import io
from pathlib import Path
from typing import Any, cast

import orjson
import pytest
from diskcache import FanoutCache  # type: ignore[import-untyped]
from dspy.adapters.types.image import Image as DSPyImage
from dspy.clients.cache import Cache
from filelock import FileLock, Timeout
from huggingface_hub.utils._fixes import WeakFileLock
from PIL import Image as PILImage

PAYLOAD: dict[str, Any] = {
    "model": "deepseek/deepseek-chat",
    "temperature": 0.2,
    "top_p": 1.0,
    "max_tokens": 512,
    "messages": [
        {"role": "system", "content": "Improve prompt"},
        {"role": "user", "content": "Refactor SQLite repo (v1.5)"},
    ],
    "weights": [0.0, -0.0, 0.1, 0.25, 1.0, 1e-5, 1e16],
    "nested": {"b": True, "a": None, "c": {"z": 3, "y": "αβγ"}},
}
EXPECTED_PRE_UPGRADE_DIGEST = (
    "387f8dd6ea774c4b4d6c39cbe052e91e8512e0b98cdcfc30a44d509fc1743388"
)


def _flock_raises_enosys(_fd: int, _operation: int) -> None:
    raise OSError(errno.ENOSYS, "Function not implemented")


def test_filelock_acquire_release_and_reacquire(tmp_path: Path) -> None:
    lock_path = tmp_path / "resource.lock"
    lock = FileLock(str(lock_path), timeout=0.05)
    assert not lock.is_locked

    with lock:
        assert lock.is_locked

    assert not lock.is_locked

    lock.acquire()
    try:
        assert lock.is_locked
    finally:
        lock.release()
    assert not lock.is_locked


def test_filelock_contention_raises_timeout(tmp_path: Path) -> None:
    lock_path = str(tmp_path / "contended.lock")
    first = FileLock(lock_path, timeout=0.05)
    second = FileLock(lock_path, timeout=0.05)

    with first:
        with pytest.raises(Timeout):
            second.acquire()
        assert not second.is_locked

    with second:
        assert second.is_locked


def test_weak_file_lock_acquire_release_and_timeout(tmp_path: Path) -> None:
    lock_path = tmp_path / "weak.lock"
    with WeakFileLock(lock_path, timeout=0.05) as lock:
        assert lock.is_locked
        with pytest.raises(Timeout), WeakFileLock(lock_path, timeout=0.05):
            pass
    assert not lock.is_locked


def test_filelock_enosys_falls_back_to_soft_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fcntl, "flock", _flock_raises_enosys)
    lock_path = str(tmp_path / "enosys.lock")

    with pytest.warns(UserWarning, match="falling back to SoftFileLock"):
        lock = FileLock(lock_path, timeout=0.05)
        lock.acquire()
        try:
            assert lock.is_locked
            with pytest.raises(Timeout):
                FileLock(lock_path, timeout=0.05).acquire()
        finally:
            lock.release()
    assert not lock.is_locked


def test_weak_file_lock_enosys_falls_back_to_soft_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fcntl, "flock", _flock_raises_enosys)
    lock_path = tmp_path / "weak-enosys.lock"

    with (
        pytest.warns(UserWarning, match="falling back to SoftFileLock"),
        WeakFileLock(lock_path, timeout=0.05) as lock,
    ):
        assert lock.is_locked
    assert not lock.is_locked


def test_dspy_image_png_round_trip(tmp_path: Path) -> None:
    source = PILImage.new("RGB", (4, 4), color=(12, 34, 56))
    png_path = tmp_path / "sample.png"
    source.save(png_path, format="PNG")

    from_path = DSPyImage(str(png_path))
    assert from_path.url.startswith("data:image/png;base64,")
    decoded = PILImage.open(
        io.BytesIO(base64.b64decode(from_path.url.split(",", 1)[1]))
    )
    assert decoded.format == "PNG"
    assert decoded.size == (4, 4)
    assert decoded.convert("RGB").getpixel((0, 0)) == (12, 34, 56)

    from_bytes = DSPyImage(png_path.read_bytes())
    assert from_bytes.url.startswith("data:image/png;base64,")
    decoded_from_bytes = PILImage.open(
        io.BytesIO(base64.b64decode(from_bytes.url.split(",", 1)[1]))
    )
    assert decoded_from_bytes.format == "PNG"
    assert decoded_from_bytes.convert("RGB").getpixel((0, 0)) == (12, 34, 56)
    assert from_path.format() == [
        {"type": "image_url", "image_url": {"url": from_path.url}}
    ]


def test_dspy_image_jpeg_round_trip(tmp_path: Path) -> None:
    source = PILImage.new("RGB", (8, 6), color=(200, 100, 50))
    jpeg_path = tmp_path / "sample.jpg"
    source.save(jpeg_path, format="JPEG", quality=95)

    from_path = DSPyImage(str(jpeg_path))
    assert from_path.url.startswith("data:image/jpeg;base64,")
    decoded = PILImage.open(
        io.BytesIO(base64.b64decode(from_path.url.split(",", 1)[1]))
    )
    assert decoded.format == "JPEG"
    assert decoded.size == (8, 6)
    red, green, blue = cast(
        tuple[int, int, int], decoded.convert("RGB").getpixel((0, 0))
    )
    assert abs(red - 200) <= 10
    assert abs(green - 100) <= 10
    assert abs(blue - 50) <= 10

    from_bytes = DSPyImage(jpeg_path.read_bytes())
    assert from_bytes.url.startswith("data:image/jpeg;base64,")
    decoded_from_bytes = PILImage.open(
        io.BytesIO(base64.b64decode(from_bytes.url.split(",", 1)[1]))
    )
    assert decoded_from_bytes.format == "JPEG"
    assert decoded_from_bytes.size == (8, 6)


def test_orjson_sorted_key_digest_matches_pre_upgrade() -> None:
    digest = hashlib.sha256(
        orjson.dumps(PAYLOAD, option=orjson.OPT_SORT_KEYS)
    ).hexdigest()
    assert digest == EXPECTED_PRE_UPGRADE_DIGEST


def test_dspy_cache_key_matches_pre_upgrade_digest() -> None:
    cache = Cache(
        enable_disk_cache=False,
        enable_memory_cache=True,
        disk_cache_dir="",
    )
    assert cache.cache_key(PAYLOAD) == EXPECTED_PRE_UPGRADE_DIGEST


def test_dspy_disk_cache_fanout_set_get_evict(tmp_path: Path) -> None:
    cache = Cache(
        enable_disk_cache=True,
        enable_memory_cache=True,
        disk_cache_dir=str(tmp_path / "dspy-cache"),
    )
    request: dict[str, Any] = {
        "model": "test-model",
        "messages": [{"role": "user", "content": "hello"}],
    }
    value: dict[str, Any] = {"answer": "ok", "score": 1.0}
    fanout = cache.disk_cache
    assert isinstance(fanout, FanoutCache)
    try:
        cache.put(request, value)
        cache.reset_memory_cache()
        assert cache.get(request) == value

        fanout.set("tagged-key", "tagged-value", tag="compat")
        assert fanout.get("tagged-key") == "tagged-value"
        assert fanout.evict("compat") == 1
        assert fanout.get("tagged-key") is None
    finally:
        fanout.close()
