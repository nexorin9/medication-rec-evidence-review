"""退避重试队列测试：可查可重放、指数退避、毒丸隔离、与幂等键联动只一份复核单。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from rxrec.store.batches import BatchLedger
from rxrec.writeback import queue as queue_module
from rxrec.writeback.pharmacy import (
    OUTCOME_BUSINESS_ERROR,
    OUTCOME_IDEMPOTENT_REPLAY,
    OUTCOME_SUCCESS,
    OUTCOME_TIMEOUT,
    Receipt,
    WritebackResult,
)
from rxrec.writeback.queue import (
    DEFAULT_BASE_SECONDS,
    DEFAULT_MAX_ATTEMPTS,
    STATUS_DUE,
    STATUS_INFLIGHT,
    STATUS_POISON,
    RetryQueue,
    writeback_pending_summary,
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
                "evidence_refs": [],
                "review_status": status,
                "suggestion_draft": "请核对",
            }
        ],
    }


def success_result(receipt_no: str = "R-SERVER-001") -> WritebackResult:
    return WritebackResult(
        outcome=OUTCOME_SUCCESS,
        ok=True,
        receipt=Receipt(receipt_no, "accepted", "2026-11-18T10:20:30"),
    )


# --------------------------------------------------------------------------
# 队列可查 / 可重放
# --------------------------------------------------------------------------


def test_enqueue_and_dequeue_due(tmp_path) -> None:
    queue = RetryQueue(tmp_path / "retry.sqlite3")
    item_id = queue.enqueue(body(), last_error="写回超时")
    assert item_id > 0
    assert queue.pending_count() == 1
    assert queue.pending_summary() == "1条待写回"

    items = queue.dequeue_due()
    assert len(items) == 1
    item = items[0]
    assert item.id == item_id
    assert item.patient_ref == PATIENT
    assert item.batch_ref == BATCH
    assert item.payload["findings"][0]["review_status"] == "已确认"
    assert item.retry_count == 0
    assert item.last_error == "写回超时"
    assert item.status == STATUS_INFLIGHT
    assert queue.pending_count() == 1, "inflight 仍算待写回"


def test_same_key_same_payload_does_not_enqueue_twice(tmp_path) -> None:
    queue = RetryQueue(tmp_path / "retry.sqlite3")
    first = queue.enqueue(body())
    second = queue.enqueue(body())
    assert first == second
    assert queue.pending_count() == 1


def test_not_due_items_are_not_dequeued(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 11, 18, 10, 0, 0)
    monkeypatch.setattr(queue_module, "_now", lambda: fixed)
    queue = RetryQueue(tmp_path / "retry.sqlite3", base_seconds=2)
    item_id = queue.enqueue(body())
    queue.mark_failure(item_id, "第一次超时")

    assert queue.dequeue_due(now="2026-11-18T10:00:01") == []
    assert len(queue.dequeue_due(now="2026-11-18T10:00:02")) == 1


def test_mark_success_clears_the_queue(tmp_path) -> None:
    queue = RetryQueue(tmp_path / "retry.sqlite3")
    item_id = queue.enqueue(body())
    queue.mark_success(item_id)
    assert queue.pending_count() == 0
    assert queue.dequeue_due(force=True) == []


# --------------------------------------------------------------------------
# 指数退避与毒丸隔离
# --------------------------------------------------------------------------


def test_exponential_backoff_base_two_and_poison_at_fifth_failure(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixed = datetime(2026, 11, 18, 10, 0, 0)
    monkeypatch.setattr(queue_module, "_now", lambda: fixed)
    queue = RetryQueue(tmp_path / "retry.sqlite3", base_seconds=DEFAULT_BASE_SECONDS, max_attempts=5)
    item_id = queue.enqueue(body())

    expected_delays = [2, 4, 8, 16]
    for attempt, delay in enumerate(expected_delays, start=1):
        queue.mark_failure(item_id, f"第 {attempt} 次失败")
        item = queue.get(item_id)
        assert item is not None
        assert item.retry_count == attempt
        assert datetime.fromisoformat(item.next_retry_at) == fixed + timedelta(seconds=delay)

    # 第 5 次失败达到上限 → poison 隔离
    queue.mark_failure(item_id, "第 5 次失败")
    poisoned = queue.get(item_id)
    assert poisoned is not None
    assert poisoned.retry_count == DEFAULT_MAX_ATTEMPTS
    assert poisoned.status == STATUS_POISON
    assert queue.pending_count() == 0
    assert queue.pending_count(include_poison=True) == 1


def test_poison_items_are_never_replayed(tmp_path) -> None:
    queue = RetryQueue(tmp_path / "retry.sqlite3", max_attempts=2)
    item_id = queue.enqueue(body())
    queue.mark_poison(item_id, "业务错误不重试")
    called: list[int] = []

    def fake_submit(item) -> WritebackResult:
        called.append(item.id)
        return success_result()

    queue.resume(submit_fn=fake_submit, force=True)
    assert called == [], "毒丸不得自动重放"
    assert queue.pending_count(include_poison=True) == 1


def test_business_error_is_poisoned_without_retry(tmp_path) -> None:
    queue = RetryQueue(tmp_path / "retry.sqlite3")
    queue.enqueue(body())
    results = queue.resume(
        submit_fn=lambda item: WritebackResult(
            outcome=OUTCOME_BUSINESS_ERROR, ok=False, error_code="RX_V04", message="业务错误"
        ),
        force=True,
    )
    assert results[0].needs_retry is False
    assert queue.pending_count() == 0
    assert queue.pending_count(include_poison=True) == 1


def test_config_from_environment(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RXREC_RETRY_BASE_SECONDS", "3")
    monkeypatch.setenv("RXREC_RETRY_MAX_ATTEMPTS", "4")
    monkeypatch.setenv("RXREC_RETRY_DB", str(tmp_path / "from-env.sqlite3"))
    queue = RetryQueue()
    assert queue.base_seconds == 3
    assert queue.max_attempts == 4
    assert (tmp_path / "from-env.sqlite3").exists()


def test_pending_summary_counts_only_live_items(tmp_path) -> None:
    assert writeback_pending_summary(0) == "0条待写回"
    queue = RetryQueue(tmp_path / "retry.sqlite3")
    assert queue.pending_summary() == "0条待写回"
    queue.enqueue(body())
    assert queue.pending_summary() == "1条待写回"


# --------------------------------------------------------------------------
# resume 与幂等键联动
# --------------------------------------------------------------------------


def test_resume_success_clears_queue_and_keeps_one_review(tmp_path) -> None:
    """重放成功后清队列，且与台账联动只补同一份复核单。"""
    ledger = BatchLedger(tmp_path / "ledger.sqlite3")
    ledger.mark_pending_writeback(
        patient_ref=PATIENT, batch_ref=BATCH, payload=body(), operator="药师甲"
    )
    assert ledger.count() == 1

    queue = RetryQueue(tmp_path / "retry.sqlite3")
    queue.enqueue(body())
    results = queue.resume(
        ledger=ledger,
        operator="药师甲",
        submit_fn=lambda item: success_result(),
        force=True,
    )
    assert results[0].ok
    assert queue.pending_count() == 0
    assert ledger.count() == 1, "重放成功不得产生第二份复核单"
    record = ledger.by_batch(BATCH)[0]
    assert record.receipt_no == "R-SERVER-001"
    assert record.review_state == "submitted"


def test_idempotent_replay_result_also_clears_queue(tmp_path) -> None:
    queue = RetryQueue(tmp_path / "retry.sqlite3")
    queue.enqueue(body())
    results = queue.resume(
        submit_fn=lambda item: WritebackResult(
            outcome=OUTCOME_IDEMPOTENT_REPLAY,
            ok=True,
            receipt=Receipt("R-SAME", "accepted", "2026-11-18T10:20:30"),
            message="幂等重投",
        ),
        force=True,
    )
    assert results[0].outcome == OUTCOME_IDEMPOTENT_REPLAY
    assert queue.pending_count() == 0


def test_timeout_result_requeues_with_backoff(tmp_path) -> None:
    queue = RetryQueue(tmp_path / "retry.sqlite3")
    item_id = queue.enqueue(body())
    queue.resume(
        submit_fn=lambda item: WritebackResult(
            outcome=OUTCOME_TIMEOUT, ok=False, needs_retry=True, message="超时"
        ),
        force=True,
    )
    # 退避后重新入队：出队前仍是 due。
    requeued = queue.get(item_id)
    assert requeued is not None
    assert requeued.retry_count == 1
    assert requeued.status == STATUS_DUE
    # 出队即 inflight。
    item = queue.dequeue_due(force=True)[0]
    assert item.retry_count == 1
    assert item.status == STATUS_INFLIGHT
