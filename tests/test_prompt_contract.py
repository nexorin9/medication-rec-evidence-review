"""提示词契约与 schema 一致性测试。

覆盖：字段名单两处一致、越界行号判 undecidable、枚举越界被拒、
提示词不出现具体处置类措辞。
"""

from __future__ import annotations

import pytest

from rxrec.gateway.prompts import (
    ISSUE_TYPES,
    JUDGEMENT_FIELDS,
    JUDGEMENTS_SCHEMA,
    PROMPT_NORMALIZE,
    PROMPT_RECALL,
    SEVERITIES,
    UNDECIDABLE,
    validate_judgements,
)


def _item(**overrides):
    """一条合规 judgement；用 overrides 制造单字段违约。"""
    item = {
        "source": "外院处方_脱敏样例.xlsx",
        "line_no": 6,
        "drug_normalized": "阿莫西林",
        "issue_type": "cross_org_duplicate",
        "severity": "high",
        "candidate_basis_id": "C1",
        "reason": "通用名一致，可归一为同一成分键",
        "confidence": 0.8,
        "needs_manual_review": True,
    }
    item.update(overrides)
    return item


def _payload(*items):
    return {"judgements": list(items)}


@pytest.mark.parametrize("prompt", [PROMPT_NORMALIZE, PROMPT_RECALL])
def test_prompt_lists_exactly_the_schema_fields(prompt: str) -> None:
    """提示词正文里的字段名与 schema 必填项一一对应。"""
    schema_fields = JUDGEMENTS_SCHEMA["properties"]["judgements"]["items"]["required"]
    assert tuple(schema_fields) == JUDGEMENT_FIELDS
    for field in JUDGEMENT_FIELDS:
        assert field in prompt


@pytest.mark.parametrize("prompt", [PROMPT_NORMALIZE, PROMPT_RECALL])
def test_prompt_contains_in_house_constraints(prompt: str) -> None:
    assert "表述归一" in prompt
    assert "候选召回" in prompt
    assert UNDECIDABLE in prompt
    assert "不猜测" in prompt


@pytest.mark.parametrize("prompt", [PROMPT_NORMALIZE, PROMPT_RECALL])
def test_prompt_has_no_treatment_or_diagnosis_phrases(prompt: str) -> None:
    for forbidden in ("诊断建议", "治疗建议", "处方建议"):
        assert forbidden not in prompt


def test_valid_judgement_passes() -> None:
    valid_lines = {("外院处方_脱敏样例.xlsx", 6)}
    valid, invalid = validate_judgements(_payload(_item()), valid_lines)
    assert len(valid) == 1
    assert invalid == []


def test_out_of_range_line_is_undecidable() -> None:
    """模型编造的行号不在给定材料里：该条判 undecidable，不采纳。"""
    valid_lines = {("外院处方_脱敏样例.xlsx", 6)}
    valid, invalid = validate_judgements(_payload(_item(line_no=999)), valid_lines)
    assert valid == []
    assert len(invalid) == 1
    assert invalid[0]["reason"] == "evidence_out_of_range"
    assert invalid[0]["verdict"] == UNDECIDABLE


def test_out_of_range_source_is_undecidable() -> None:
    valid_lines = {("外院处方_脱敏样例.xlsx", 6)}
    valid, invalid = validate_judgements(_payload(_item(source="不存在的材料.csv")), valid_lines)
    assert valid == []
    assert invalid[0]["verdict"] == UNDECIDABLE


def test_enum_out_of_range_is_rejected() -> None:
    """问题类型、严重程度超出取值域一律拒收。"""
    valid_lines = {("外院处方_脱敏样例.xlsx", 6)}
    _, bad_issue = validate_judgements(_payload(_item(issue_type=" invented ")), valid_lines)
    assert bad_issue[0]["reason"] == "schema_violation"
    assert "issue_type" in bad_issue[0]["detail"]

    _, bad_severity = validate_judgements(_payload(_item(severity="critical")), valid_lines)
    assert bad_severity[0]["reason"] == "schema_violation"
    assert "severity" in bad_severity[0]["detail"]
    assert "critical" not in SEVERITIES
    assert " invented " not in ISSUE_TYPES


def test_missing_field_and_extra_field_are_rejected() -> None:
    valid_lines = {("外院处方_脱敏样例.xlsx", 6)}
    item = _item()
    del item["reason"]
    _, invalid = validate_judgements(_payload(item), valid_lines)
    assert invalid[0]["reason"] == "schema_violation"

    _, invalid = validate_judgements(_payload(_item(extra_field="多余")), valid_lines)
    assert invalid[0]["reason"] == "schema_violation"


def test_mixed_batch_keeps_only_clean_items() -> None:
    valid_lines = {("外院处方_脱敏样例.xlsx", 6), ("本院医嘱导出.csv", 2)}
    payload = _payload(
        _item(),
        _item(line_no=999),
        _item(source="本院医嘱导出.csv", line_no=2, severity="low"),
    )
    valid, invalid = validate_judgements(payload, valid_lines)
    assert len(valid) == 2
    assert len(invalid) == 1


def test_invalid_payload_shape_is_undecidable() -> None:
    valid, invalid = validate_judgements({}, set())
    assert valid == []
    assert invalid[0]["verdict"] == UNDECIDABLE
