"""提交前校验测试：未勾选被拒、只发勾选项、降级态禁写回、判不出不被清空。"""

from __future__ import annotations

from rxrec.store.state import VerdictState
from rxrec.writeback.guard import (
    DEGRADED_MARKER,
    ValidationResult,
    validate_submission,
)
from rxrec.writeback.pharmacy import WRITEBACK_FINDING_FIELDS

PATIENT = "PX-2026-0011"
BATCH = "B-20261118-01"


def finding(
    fid: str,
    *,
    verdict: str = "flagged",
    status: str = "已确认",
    source: str = "外院处方_脱敏样例.xlsx",
    line_no: int = 3,
    **extra: object,
) -> dict[str, object]:
    item: dict[str, object] = {
        "finding_id": fid,
        "patient_ref": PATIENT,
        "batch_ref": BATCH,
        "drug_code": "X-1",
        "issue_type": "cross_org_duplicate",
        "severity": "high",
        "basis_rule_id": "C1",
        "evidence_refs": [{"source": source, "line_no": line_no, "field": "药名", "excerpt": "阿莫西林"}],
        "review_status": status,
        "suggestion_draft": "请核对",
        "verdict": verdict,
    }
    item.update(extra)
    return item


def validate(findings, checked_ids, *, degraded: bool = False, reviewer: str = "药师甲"):
    return validate_submission(
        findings,
        degraded=degraded,
        reviewer=reviewer,
        checked_ids=set(checked_ids),
        patient_ref=PATIENT,
        batch_ref=BATCH,
    )


# --------------------------------------------------------------------------
# 未勾选被拒并点名条目与行号
# --------------------------------------------------------------------------


def test_unchecked_finding_is_rejected_with_id_and_source_line() -> None:
    findings = [
        finding("F-001", status="已确认", source="外院处方.xlsx", line_no=7),
        finding("F-002", status="待确认", source="本院医嘱.csv", line_no=12),
    ]
    result = validate(findings, {"F-001"})

    assert result.ok is False
    assert result.body is None
    assert any("F-002" in error for error in result.errors)
    assert any("本院医嘱.csv" in error and "第 12 行" in error for error in result.errors), (
        "未勾选项要指出来源文件与行号"
    )


def test_empty_checked_set_is_rejected() -> None:
    result = validate([finding("F-001")], set())
    assert result.ok is False
    assert any("空复核单" in error for error in result.errors)


def test_missing_reviewer_is_rejected() -> None:
    result = validate([finding("F-001")], {"F-001"}, reviewer="")
    assert result.ok is False
    assert any("复核人" in error for error in result.errors)


def test_invalid_review_status_is_rejected() -> None:
    result = validate([finding("F-001", status="待确认")], {"F-001"})
    assert result.ok is False
    assert any("取值域" in error for error in result.errors)


def test_checked_id_out_of_batch_is_rejected() -> None:
    result = validate([finding("F-001")], {"F-001", "F-GHOST"})
    assert result.ok is False
    assert any("F-GHOST" in error for error in result.errors)


# --------------------------------------------------------------------------
# 只发勾选项
# --------------------------------------------------------------------------


def test_body_contains_only_checked_findings() -> None:
    findings = [
        finding("F-001", status="已确认"),
        finding("F-002", status="需修改"),
        finding("F-003", status="不适用"),
    ]
    result = validate(findings, {"F-001", "F-003"})
    assert isinstance(result, ValidationResult)
    assert result.ok, result.errors
    assert [item["drug_code"] for item in result.checked_findings] == ["X-1", "X-1"]
    assert result.body is not None
    assert len(result.body["findings"]) == 2 == len({"F-001", "F-003"})
    assert all(set(item) == set(WRITEBACK_FINDING_FIELDS) for item in result.body["findings"])
    assert result.body["patient_ref"] == PATIENT
    assert result.body["batch_ref"] == BATCH


# --------------------------------------------------------------------------
# 降级态禁写回
# --------------------------------------------------------------------------


def test_degraded_flag_forbids_writeback() -> None:
    findings = [finding("F-001")]
    result = validate(findings, {"F-001"}, degraded=True)
    assert result.ok is False
    assert result.body is None
    assert any(DEGRADED_MARKER in error for error in result.errors)


def test_degraded_header_marker_on_first_finding_forbids_writeback() -> None:
    findings = [finding("F-001", note="本批只跑确定性规则，模型复核未执行")]
    result = validate(findings, {"F-001"})
    assert result.ok is False
    assert any(DEGRADED_MARKER in error for error in result.errors)


def test_model_executed_false_forbids_writeback() -> None:
    findings = [finding("F-001", model_executed=False)]
    result = validate(findings, {"F-001"})
    assert result.ok is False
    assert result.body is None


# --------------------------------------------------------------------------
# 判不出条目不阻塞但不得被清空
# --------------------------------------------------------------------------


def test_undecidable_does_not_block_but_is_kept_with_marker() -> None:
    findings = [
        finding("F-001", verdict=VerdictState.UNDECIDABLE, status="需修改", human_confirmation=True),
        finding("F-002", status="已确认"),
    ]
    result = validate(findings, {"F-001", "F-002"})
    assert result.ok, result.errors
    assert [item["finding_id"] for item in result.undecidable_kept] == ["F-001"]
    assert all(item["verdict"] == VerdictState.UNDECIDABLE for item in result.undecidable_kept)
    assert result.body is not None
    assert len(result.body["findings"]) == 2
    assert findings[0]["verdict"] == VerdictState.UNDECIDABLE, "校验器不得把判不出清成 cleared"


def test_undecidable_without_human_confirmation_is_rejected() -> None:
    findings = [finding("F-001", verdict=VerdictState.UNDECIDABLE, status="待确认")]
    result = validate(findings, set())
    assert result.ok is False
    assert any("人工确认位" in error for error in result.errors)
    assert findings[0]["verdict"] == VerdictState.UNDECIDABLE


def test_undecidable_is_not_rewritten_to_cleared_even_when_checked() -> None:
    item = finding("F-001", verdict=VerdictState.UNDECIDABLE, status="已确认", human_confirmation=True)
    before = dict(item)
    result = validate([item], {"F-001"})
    assert result.ok
    assert item == before, "校验过程只读，不改写任何判定态"
    assert item["verdict"] == VerdictState.UNDECIDABLE
