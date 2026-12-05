"""按需取回测试：成功、不存在、过期、哈希不符、审计、索引可解析。"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import pytest

from rxrec.engine.errors import EvidenceMismatchError
from rxrec.engine.retrieve import (
    MarkerExpiredError,
    MarkerHashMismatchError,
    MarkerNotFoundError,
    RetrievalError,
    retrieve,
)
from rxrec.export.evidence_index import build_index_from_origins, line_digest
from rxrec.findings.evidence import EvidenceRef
from rxrec.findings.model import Finding
from rxrec.store.origins import OriginStore, compute_key, marker_for

PAYLOAD = "外院处方_脱敏样例.xlsx 第 1 行\n第 2 行 阿莫西林 0.5g tid"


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


def _store(tmp_path: Path, **kwargs) -> OriginStore:
    return OriginStore(tmp_path / "origins.sqlite3", clock=_Clock(), **kwargs)


def _finding(line_no: int, marker: str) -> Finding:
    return Finding(
        issue_type="跨机构重复给药",
        severity="高",
        basis_rule_id="C1",
        basis_file="处方审核规范.md",
        basis_title="医疗机构处方审核规范",
        basis_doc="国卫办医发〔2018〕14 号",
        basis_clause="第十五条",
        basis_excerpt="应对重复给药进行审核",
        drug_code="A001",
        drug_name="阿莫西林",
        generic_name="阿莫西林",
        source_org_codes=["ORG-1"],
        evidence_refs=[
            EvidenceRef(source=marker, line_no=line_no, field="药品名称", excerpt="阿莫西林")
        ],
    )


def test_retrieve_success(tmp_path: Path) -> None:
    store = _store(tmp_path)
    key = store.put(PAYLOAD, source="外院处方")
    result = retrieve(marker_for(PAYLOAD), store, actor="药师甲")
    assert result.payload == PAYLOAD
    assert result.key == key
    assert result.audit["actor"] == "药师甲"
    assert result.audit["marker"] == marker_for(PAYLOAD)
    assert result.audit["retrieved_at"]


def test_missing_marker_is_explicit(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with pytest.raises(MarkerNotFoundError) as raised:
        retrieve(marker_for("从未写入"), store)
    assert "不存在" in str(raised.value)


def test_expired_marker_is_explicit(tmp_path: Path) -> None:
    clock = _Clock()
    store = OriginStore(
        tmp_path / "origins.sqlite3",
        clock=clock,
        idle_ttl_seconds=10,
        absolute_ttl_seconds=100,
    )
    marker = marker_for(PAYLOAD)
    store.put(PAYLOAD, source="外院处方")
    clock.now = 1011
    with pytest.raises(MarkerExpiredError) as raised:
        retrieve(marker, store)
    assert "过期" in str(raised.value)


def test_hash_mismatch_is_explicit(tmp_path: Path) -> None:
    store = _store(tmp_path)
    marker = marker_for(PAYLOAD)
    store.put(PAYLOAD, source="外院处方")
    with sqlite3.connect(str(tmp_path / "origins.sqlite3")) as connection:
        connection.execute(
            "UPDATE origins SET payload = ? WHERE key = ?", ("篡改后的原文", compute_key(PAYLOAD))
        )
    with pytest.raises(MarkerHashMismatchError) as raised:
        retrieve(marker, store)
    assert "哈希不符" in str(raised.value)


def test_bad_marker_format_is_explicit(tmp_path: Path) -> None:
    with pytest.raises(RetrievalError):
        retrieve("<<origin:bad>>", _store(tmp_path))


def test_audit_log_has_no_payload(tmp_path: Path) -> None:
    store = _store(tmp_path)
    marker = marker_for(PAYLOAD)
    store.put(PAYLOAD, source="外院处方")
    capture = _Capture()
    logger = logging.getLogger("rxrec.engine.retrieve")
    previous_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(capture)
    try:
        retrieve(marker, store, actor="药师乙")
    finally:
        logger.removeHandler(capture)
        logger.setLevel(previous_level)
    assert capture.messages
    for message in capture.messages:
        assert "阿莫西林" not in message
        assert marker in message


def test_index_from_origins_resolves_each_marker(tmp_path: Path) -> None:
    store = _store(tmp_path)
    marker = marker_for(PAYLOAD)
    store.put(PAYLOAD, source="外院处方")
    payload = build_index_from_origins([_finding(2, marker)], store)
    assert payload["count"] == 1
    entry = payload["entries"][0]
    assert entry["marker"] == marker
    assert entry["key"] == compute_key(PAYLOAD)
    assert entry["line_no"] == 2
    assert entry["line_sha256"] == line_digest("第 2 行 阿莫西林 0.5g tid")
    assert retrieve(marker, store).payload.splitlines()[1] == "第 2 行 阿莫西林 0.5g tid"


def test_index_rejects_out_of_range_line(tmp_path: Path) -> None:
    store = _store(tmp_path)
    marker = marker_for(PAYLOAD)
    store.put(PAYLOAD, source="外院处方")
    with pytest.raises(EvidenceMismatchError):
        build_index_from_origins([_finding(99, marker)], store)
