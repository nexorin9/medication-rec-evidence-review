"""原文留底库测试：写入取回、过期清理、幂等、标记反解、失败中止、日志非载荷。"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from pathlib import Path

import pytest

from rxrec.store.origins import (
    OriginExpiredError,
    OriginIntegrityError,
    OriginNotFoundError,
    OriginReadError,
    OriginWriteError,
    OriginStore,
    compute_key,
    marker_for,
    resolve,
)

PAYLOAD = "外院处方_脱敏样例.xlsx 第 6 行 阿莫西林 0.5g tid"


class _Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def test_put_and_lookup_roundtrip(tmp_path: Path) -> None:
    store = OriginStore(tmp_path / "origins.sqlite3", clock=_Clock())
    key = store.put(PAYLOAD, source="外院处方_脱敏样例.xlsx")
    record = store.lookup(marker_for(PAYLOAD))
    assert record.key == key
    assert record.payload == PAYLOAD
    assert record.source == "外院处方_脱敏样例.xlsx"
    assert store.get(marker_for(PAYLOAD)) == PAYLOAD


def test_expired_entry_is_lazily_purged(tmp_path: Path) -> None:
    clock = _Clock()
    store = OriginStore(
        tmp_path / "origins.sqlite3",
        clock=clock,
        idle_ttl_seconds=10,
        absolute_ttl_seconds=100,
    )
    marker = marker_for(PAYLOAD)
    store.put(PAYLOAD, source="处方")
    clock.now = 1011
    with pytest.raises(OriginExpiredError):
        store.lookup(marker)
    assert store.count() == 0, "读取时惰性清理应删掉过期条目"


def test_same_payload_is_idempotent(tmp_path: Path) -> None:
    store = OriginStore(tmp_path / "origins.sqlite3", clock=_Clock())
    first = store.put(PAYLOAD, source="处方")
    second = store.put(PAYLOAD, source="处方")
    assert first == second
    assert store.count() == 1


def test_marker_resolves_back_to_key(tmp_path: Path) -> None:
    marker = marker_for(PAYLOAD)
    expected = hashlib.sha256(PAYLOAD.encode("utf-8")).hexdigest()
    assert marker == f"<<origin:{expected}>>"
    assert resolve(marker) == expected == compute_key(PAYLOAD)
    with pytest.raises(OriginReadError):
        resolve("<<origin:not-a-hash>>")


def test_missing_and_hash_mismatch_are_explicit(tmp_path: Path) -> None:
    store = OriginStore(tmp_path / "origins.sqlite3", clock=_Clock())
    store.put(PAYLOAD, source="处方")
    with pytest.raises(OriginNotFoundError):
        store.lookup(marker_for("从未写入的原文"))

    key = compute_key(PAYLOAD)
    with sqlite3.connect(str(tmp_path / "origins.sqlite3")) as connection:
        connection.execute("UPDATE origins SET payload = ? WHERE key = ?", ("被改动的原文", key))
    with pytest.raises(OriginIntegrityError):
        store.lookup(marker_for(PAYLOAD))


def test_write_failure_aborts_explicitly(tmp_path: Path) -> None:
    blocked = tmp_path / "a_directory"
    blocked.mkdir()
    with pytest.raises(OriginWriteError):
        OriginStore(blocked, clock=_Clock())


def test_purge_logs_count_but_not_payload(tmp_path: Path) -> None:
    clock = _Clock()
    store = OriginStore(
        tmp_path / "origins.sqlite3",
        clock=clock,
        idle_ttl_seconds=10,
        absolute_ttl_seconds=100,
    )
    store.put(PAYLOAD, source="处方")
    capture = _Capture()
    logger = logging.getLogger("rxrec.store.origins")
    previous_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(capture)
    try:
        clock.now = 1011
        assert store.purge_expired() == 1
    finally:
        logger.removeHandler(capture)
        logger.setLevel(previous_level)
    assert capture.messages
    for message in capture.messages:
        assert PAYLOAD not in message
        assert "阿莫西林" not in message
