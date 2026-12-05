"""提交前校验：待决未勾选不放行、降级态禁写回、判不出不被清空。

校验是写回前的最后一道门禁：

1. 未勾选且状态仍待决（空/待确认/待人工判断）要拒绝，逐条点名 finding 与来源行号；
   已填成已确认/需修改/不适用但未勾选的，视为药师处理过、本次不提交，静默跳过；
2. 请求体只含药师勾选项，条数严格等于勾选条数；
3. ``degraded=True``（模型复核未执行）禁止写回，检查入参 flag 与 findings[0] 的头部标记；
4. ``undecidable`` 不阻塞提交，但必须保留判定标记与人工确认位，绝不被清成 ``cleared``。

本模块只读 findings，不修改任何判定态；模型与工具不能靠校验器推进状态。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from rxrec.writeback.pharmacy import (
    REVIEW_STATUS_VALUES,
    build_submission_body,
)

#: 导出包头部标记（manifest.model.note 里的原文）
DEGRADED_MARKER = "模型复核未执行"

#: 判不出条目的判定标记与人工确认位
UNDECIDABLE_MARK = "undecidable"
HUMAN_CONFIRMATION_FIELD = "human_confirmation"


@dataclass
class ValidationResult:
    """校验结果：是否放行、错误清单、勾选项、判不出保留项、待发请求体。"""

    ok: bool
    errors: list[str] = field(default_factory=list)
    checked_findings: list[Any] = field(default_factory=list)
    undecidable_kept: list[Any] = field(default_factory=list)
    body: dict[str, Any] | None = None


def _get(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def _finding_id(item: Any, index: int) -> str:
    value = str(_get(item, "finding_id") or "")
    return value or f"第 {index} 条"


def _source_lines(item: Any) -> str:
    """来源行号串：逐条点名，供药师按图索骥。"""
    refs = _get(item, "evidence_refs") or []
    parts: list[str] = []
    for ref in refs:
        if isinstance(ref, Mapping):
            source = str(ref.get("source") or "")
            line = ref.get("line_no")
        else:
            source = str(_get(ref, "source") or "")
            line = _get(ref, "line_no")
        if source and line:
            parts.append(f"{source} 第 {line} 行")
        elif line:
            parts.append(f"第 {line} 行")
    return "、".join(parts) if parts else "来源行号缺失"


def _verdict(item: Any) -> str:
    return str(_get(item, "verdict") or "")


def _review_status(item: Any) -> str:
    return str(_get(item, "review_status") or "")


def _has_human_confirmation(item: Any) -> bool:
    """判不出条目的「人工确认位」：显式布尔或药师勾选状态均可证明。"""
    if bool(_get(item, HUMAN_CONFIRMATION_FIELD, False)):
        return True
    return _review_status(item) in REVIEW_STATUS_VALUES


def _detect_degraded(findings: Sequence[Any], degraded: bool) -> bool:
    """模型复核未执行：入参 flag 或 findings[0]（及其余条目）上的头部标记。"""
    if degraded:
        return True
    for item in findings:
        if bool(_get(item, "degraded", False)) or bool(_get(item, "model_degraded", False)):
            return True
        if _get(item, "model_executed", None) is False:
            return True
        note = str(_get(item, "note") or _get(item, "模型复核未执行") or "")
        if DEGRADED_MARKER in note:
            return True
    return False


def validate_submission(
    findings: Sequence[Any],
    *,
    degraded: bool,
    reviewer: str,
    checked_ids: set[str] | frozenset[str],
    patient_ref: str = "",
    batch_ref: str = "",
) -> ValidationResult:
    """校验一次提交；任何错误都不产出 body，避免误发。"""
    errors: list[str] = []
    checked_findings: list[Any] = []
    undecidable_kept: list[Any] = []

    if _detect_degraded(findings, degraded):
        errors.append(f"{DEGRADED_MARKER}，降级态禁止写回")
    if not str(reviewer or "").strip():
        errors.append("缺少复核人，复核单不能无人签字")
    if not checked_ids:
        errors.append("没有药师勾选项，禁止提交空复核单")

    for index, item in enumerate(findings, start=1):
        fid = _finding_id(item, index)
        where = _source_lines(item)
        verdict = _verdict(item)
        is_checked = fid in checked_ids

        if verdict == UNDECIDABLE_MARK:
            # 判不出不阻塞，但必须留着判定标记与人工确认位，且绝不被清成 cleared。
            if not _has_human_confirmation(item):
                errors.append(f"{fid}（{where}）判不出但未保留人工确认位，不得写回或清成 cleared")
            undecidable_kept.append(item)

        if not is_checked:
            status = _review_status(item)
            if status in REVIEW_STATUS_VALUES:
                # 已填成「已确认/需修改/不适用」说明药师处理过，只是本次不提交：
                # 静默跳过，不进 body，也不当作漏勾选误拒。
                continue
            # 空 / 待确认 / 待人工判断等仍是待决态，视为药师大概率漏勾：点名行号拒绝。
            if verdict != UNDECIDABLE_MARK:
                errors.append(
                    f"{fid}（{where}）复核状态未勾选，拒绝写回：{status or '空'}"
                )
            continue

        status = _review_status(item)
        if status not in REVIEW_STATUS_VALUES:
            errors.append(
                f"{fid}（{where}）复核状态 {status!r} 不在取值域（已确认/需修改/不适用）"
            )
            continue
        checked_findings.append(item)

    for fid in sorted(str(value) for value in checked_ids):
        if not any(_finding_id(item, index) == fid for index, item in enumerate(findings, start=1)):
            errors.append(f"勾选项 {fid} 不在本批 findings 中，拒绝写回")

    if errors:
        return ValidationResult(
            ok=False,
            errors=errors,
            checked_findings=checked_findings,
            undecidable_kept=undecidable_kept,
        )

    body = build_submission_body(checked_findings, patient_ref, batch_ref)
    assert len(body["findings"]) == len(checked_ids), "body 条数必须等于勾选条数"
    return ValidationResult(
        ok=True,
        errors=[],
        checked_findings=checked_findings,
        undecidable_kept=undecidable_kept,
        body=body,
    )


__all__ = [
    "DEGRADED_MARKER",
    "HUMAN_CONFIRMATION_FIELD",
    "UNDECIDABLE_MARK",
    "ValidationResult",
    "validate_submission",
]
