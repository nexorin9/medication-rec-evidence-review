"""写回协议兼容：四语义 × 期望行为矩阵 + 替身隔离断言。

替身只用 tests/_pharmacy_stub.py 里的本地 http.server；产品代码不含替身地址，
默认配置也不指向替身端口。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from rxrec.config import PHARMACY_BASE_URL, EnvSettings
from rxrec.engine.errors import ConfigError
from rxrec.store.batches import BatchLedger, idempotency_key
from rxrec.writeback.pharmacy import (
    OUTCOME_BUSINESS_ERROR,
    OUTCOME_IDEMPOTENT_REPLAY,
    OUTCOME_PARTIAL_SUCCESS,
    OUTCOME_SUCCESS,
    OUTCOME_TIMEOUT,
    WRITEBACK_PATH,
    submit_review,
)
from rxrec.writeback.queue import RetryQueue

from _pharmacy_stub import PharmacyStub

PATIENT = "PX-2026-0011"
BATCH = "B-20261118-01"
PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def stub():
    server = PharmacyStub().start()
    yield server
    server.stop()


def env_for(server: PharmacyStub) -> EnvSettings:
    """测试环境把端点指向本地替身；产品默认配置不含替身地址。"""
    return EnvSettings(values={PHARMACY_BASE_URL: server.base_url, "PHARMACY_TOKEN": "stub-token"})


def checked(n: int = 1) -> list[dict[str, object]]:
    return [
        {
            "drug_code": f"DRUG-{index}",
            "issue_type": "cross_org_duplicate",
            "severity": "high",
            "basis_rule_id": f"C{index}",
            "evidence_refs": [
                {"source": "外院处方.xlsx", "line_no": index + 3, "field": "药名", "excerpt": "阿莫西林"}
            ],
            "review_status": "已确认",
            "suggestion_draft": "请核对",
        }
        for index in range(n)
    ]


# --------------------------------------------------------------------------
# 四语义 × 期望行为矩阵
# --------------------------------------------------------------------------


def test_success_semantics(stub: PharmacyStub) -> None:
    stub.mode = "success"
    result = submit_review(checked(), PATIENT, BATCH, env=env_for(stub))

    assert result.outcome == OUTCOME_SUCCESS
    assert result.ok and not result.needs_retry
    assert result.receipt is not None
    assert result.receipt_no == "R-OK-0001"
    assert result.receipt.server_time
    assert len(stub.requests) == 1
    assert stub.requests[0]["path"] == WRITEBACK_PATH
    assert stub.requests[0]["headers"]["Idempotency-Key"] == idempotency_key(PATIENT, BATCH)


def test_business_error_code_is_reported_without_retry(stub: PharmacyStub, tmp_path) -> None:
    """业务错误码：不重试、回报错误码含义、不入重试队列。"""
    stub.mode = "business_error"
    ledger = BatchLedger(tmp_path / "ledger.sqlite3")
    queue = RetryQueue(tmp_path / "retry.sqlite3")
    result = submit_review(
        checked(), PATIENT, BATCH, env=env_for(stub), ledger=ledger, operator="药师甲"
    )

    assert result.outcome == OUTCOME_BUSINESS_ERROR
    assert result.error_code == "RX_V04"
    assert "患者标识不匹配" in result.message
    assert result.needs_retry is False
    assert queue.pending_count() == 0
    assert ledger.count() == 0
    assert len(stub.requests) == 1, "业务错误不得自动重发"


def test_timeout_goes_to_queue_and_resume_keeps_one_review(stub: PharmacyStub, tmp_path) -> None:
    """超时：进队列；重放时替身按幂等键返回同一回执，客户端不重复记账。"""
    stub.mode = "timeout"
    ledger = BatchLedger(tmp_path / "ledger.sqlite3")
    queue = RetryQueue(tmp_path / "retry.sqlite3")
    result = submit_review(
        checked(), PATIENT, BATCH, env=env_for(stub), ledger=ledger, operator="药师甲", timeout=0.2
    )

    assert result.outcome == OUTCOME_TIMEOUT
    assert result.needs_retry is True
    assert result.retry_payload is not None
    assert ledger.count() == 1
    assert ledger.by_batch(BATCH)[0].review_state == "pending_writeback"
    queue.enqueue(result.retry_payload)
    assert queue.pending_summary() == "1条待写回"

    stub.mode = "success"
    replayed = queue.resume(env=env_for(stub), ledger=ledger, operator="药师甲", force=True)
    assert replayed[0].ok
    assert replayed[0].receipt_no == "R-TIMEOUT"
    assert queue.pending_count() == 0
    assert ledger.count() == 1, "重放成功不得产生第二份复核单"
    assert ledger.by_receipt("R-TIMEOUT") is not None
    assert len(stub.requests) == 2
    assert stub.requests[0]["headers"]["Idempotency-Key"] == stub.requests[1]["headers"]["Idempotency-Key"]


def test_partial_success_only_requeues_rejected_items(stub: PharmacyStub, tmp_path) -> None:
    """部分成功：已收条目不再重发、未收条目留队列并回报差异。"""
    stub.mode = "partial_success"
    ledger = BatchLedger(tmp_path / "ledger.sqlite3")
    queue = RetryQueue(tmp_path / "retry.sqlite3")
    result = submit_review(
        checked(2), PATIENT, BATCH, env=env_for(stub), ledger=ledger, operator="药师甲"
    )

    assert result.outcome == OUTCOME_PARTIAL_SUCCESS
    assert result.needs_retry is True
    assert result.accepted_indices == [0]
    assert result.rejected_indices == [1]
    assert result.retry_payload is not None
    assert len(result.retry_payload["findings"]) == 1
    assert result.retry_payload["findings"][0]["drug_code"] == "DRUG-1"
    assert "DRUG-0" in result.message or result.rejected_items, "差异要回报出来"

    queue.enqueue(result.retry_payload)
    stub.mode = "success"
    replayed = queue.resume(env=env_for(stub), ledger=ledger, operator="药师甲", force=True)
    assert replayed[0].ok
    assert queue.pending_count() == 0
    assert ledger.count() == 1

    first_body, second_body = stub.requests[0]["body"], stub.requests[1]["body"]
    assert [item["drug_code"] for item in first_body["findings"]] == ["DRUG-0", "DRUG-1"]
    assert [item["drug_code"] for item in second_body["findings"]] == ["DRUG-1"], (
        "已收条目 DRUG-0 不得重发"
    )


def test_idempotent_replay_same_receipt_no_second_ledger_row(stub: PharmacyStub, tmp_path) -> None:
    """幂等重投：替身返回同一回执号，客户端不重复记账。"""
    stub.mode = "success"
    ledger = BatchLedger(tmp_path / "ledger.sqlite3")
    first = submit_review(
        checked(), PATIENT, BATCH, env=env_for(stub), ledger=ledger, operator="药师甲"
    )
    second = submit_review(
        checked(), PATIENT, BATCH, env=env_for(stub), ledger=ledger, operator="药师甲"
    )

    assert first.outcome == OUTCOME_SUCCESS
    assert second.outcome == OUTCOME_IDEMPOTENT_REPLAY
    assert first.receipt_no == second.receipt_no == "R-OK-0001"
    assert ledger.count() == 1
    assert ledger.by_receipt(first.receipt_no) is not None


# --------------------------------------------------------------------------
# 替身隔离
# --------------------------------------------------------------------------


def test_stub_isolation_no_placeholder_literals_in_product_code() -> None:
    """src/ 内写回代码不得含替身地址字面量。"""
    forbidden = ("127.0.0.1", "localhost", "0.0.0.0", "replace-me", "example-hospital", ":8080")
    files = sorted((PROJECT_ROOT / "src" / "rxrec" / "writeback").glob("*.py"))
    assert files, "写回模块缺失"
    for path in files:
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{path.name} 含替身字面量 {token}"


def test_default_config_does_not_point_to_stub(monkeypatch: pytest.MonkeyPatch, stub: PharmacyStub) -> None:
    """默认配置不指向替身端口；凭据缺失即报错点名。"""
    monkeypatch.delenv(PHARMACY_BASE_URL, raising=False)
    monkeypatch.delenv("PHARMACY_TOKEN", raising=False)
    with pytest.raises(ConfigError) as excinfo:
        submit_review(checked(), PATIENT, BATCH)
    assert "PHARMACY_BASE_URL" in str(excinfo.value)
    assert stub.base_url not in str(excinfo.value)
    assert str(stub.base_url).split(":")[-1] not in WRITEBACK_PATH
