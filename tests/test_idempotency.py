"""幂等键与批次台账测试：同键同载荷幂等、同键异载荷拒绝、三维反查。"""

from __future__ import annotations

import hashlib
import re

import pytest

from rxrec.store.batches import (
    BatchLedger,
    PayloadConflictError,
    idempotency_key,
    payload_fingerprint,
)

PATIENT = "PX-2026-0011"
BATCH = "B-20261118-01"


def body(status: str = "已确认") -> dict[str, object]:
    return {
        "patient_ref": PATIENT,
        "batch_ref": BATCH,
        "findings": [
            {
                "drug_code": "X",
                "issue_type": "cross_org_duplicate",
                "severity": "high",
                "basis_rule_id": "C1",
                "evidence_refs": [{"source": "a.csv", "line_no": 3, "field": "药名", "excerpt": "阿莫西林"}],
                "review_status": status,
                "suggestion_draft": "请核对",
            }
        ],
    }


# --------------------------------------------------------------------------
# 幂等键算法
# --------------------------------------------------------------------------


def test_idempotency_key_algorithm_matches_contract() -> None:
    key = idempotency_key(PATIENT, BATCH)
    assert key == hashlib.sha256(f"{PATIENT}|{BATCH}".encode("utf-8")).hexdigest()
    assert re.fullmatch(r"[0-9a-f]{64}", key), "必须是 64 位小写十六进制"


def test_idempotency_key_is_separator_sensitive() -> None:
    assert idempotency_key("A|B", "C") != idempotency_key("A", "B|C")


def test_payload_fingerprint_ignores_key_order_and_timestamps() -> None:
    """规范化 JSON 口径：键顺序与时间戳字段不影响指纹。"""
    left = {"a": 1, "b": [{"x": 1, "y": 2}], "created_at": "2026-01-01T00:00:00"}
    right = {"created_at": "2026-02-02T00:00:00", "b": [{"y": 2, "x": 1}], "a": 1}
    assert payload_fingerprint(left) == payload_fingerprint(right)


# --------------------------------------------------------------------------
# 幂等提交
# --------------------------------------------------------------------------


def test_same_batch_twice_returns_same_receipt_and_keeps_one_row(tmp_path) -> None:
    ledger = BatchLedger(tmp_path / "ledger.sqlite3")
    first = ledger.submit_once(
        patient_ref=PATIENT, batch_ref=BATCH, payload=body(), operator="药师甲"
    )
    second = ledger.submit_once(
        patient_ref=PATIENT, batch_ref=BATCH, payload=body(), operator="药师甲"
    )

    assert first.receipt_no == second.receipt_no
    assert first.idempotency_key == second.idempotency_key
    assert ledger.count() == 1, "同批两次不得产生第二份复核单"
    assert ledger.by_receipt(first.receipt_no) is not None


def test_same_key_different_payload_is_rejected(tmp_path) -> None:
    ledger = BatchLedger(tmp_path / "ledger.sqlite3")
    ledger.submit_once(patient_ref=PATIENT, batch_ref=BATCH, payload=body(), operator="药师甲")

    with pytest.raises(PayloadConflictError) as excinfo:
        ledger.submit_once(
            patient_ref=PATIENT,
            batch_ref=BATCH,
            payload=body("需修改"),
            operator="药师甲",
        )
    assert excinfo.value.idempotency_key == idempotency_key(PATIENT, BATCH)
    assert ledger.count() == 1, "冲突提交不得覆盖既有复核单"


def test_pending_then_finalize_reuses_the_same_row(tmp_path) -> None:
    """写回失败占位 → 重放成功补回执：仍是一行一份复核单。"""
    ledger = BatchLedger(tmp_path / "ledger.sqlite3")
    pending = ledger.mark_pending_writeback(
        patient_ref=PATIENT, batch_ref=BATCH, payload=body(), operator="药师甲"
    )
    assert pending.review_state == "pending_writeback"
    assert pending.receipt_no == ""
    assert ledger.count() == 1

    final = ledger.finalize(
        patient_ref=PATIENT,
        batch_ref=BATCH,
        payload=body(),
        receipt_no="R-SERVER-001",
        operator="药师甲",
    )
    assert final.receipt_no == "R-SERVER-001"
    assert ledger.count() == 1
    assert ledger.by_receipt("R-SERVER-001") is not None


# --------------------------------------------------------------------------
# 三维反查
# --------------------------------------------------------------------------


def test_three_reverse_lookup_dimensions(tmp_path) -> None:
    ledger = BatchLedger(tmp_path / "ledger.sqlite3")
    first = ledger.submit_once(
        patient_ref=PATIENT, batch_ref=BATCH, payload=body(), operator="药师甲"
    )
    ledger.submit_once(
        patient_ref=PATIENT,
        batch_ref="B-20261118-02",
        payload={**body(), "batch_ref": "B-20261118-02"},
        operator="药师甲",
    )

    assert [row.batch_ref for row in ledger.by_batch(BATCH)] == [BATCH]
    assert len(ledger.by_patient(PATIENT)) == 2
    assert ledger.by_receipt(first.receipt_no).patient_ref == PATIENT
    assert ledger.by_receipt("R-NOT-EXIST") is None


def test_default_db_path_comes_from_env(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    target = tmp_path / "from-env" / "ledger.sqlite3"
    monkeypatch.setenv("RXREC_BATCH_DB", str(target))
    assert os.environ["RXREC_BATCH_DB"] == str(target)
    ledger = BatchLedger()
    ledger.submit_once(patient_ref=PATIENT, batch_ref=BATCH, payload=body(), operator="药师甲")
    assert target.is_file()
    assert BatchLedger(target).count() == 1
