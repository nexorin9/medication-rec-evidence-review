"""归一结构与校验 schema：合法通过、非法失败、失败记录可查、置信度来源正确。"""

from __future__ import annotations

import pytest

from rxrec.adapters.base import MedicationEntry, SourceRef
from rxrec.normalize.schema import (
    CONFIDENCE_SOURCES,
    COURSE_FINITE,
    DETERMINISTIC,
    HYBRID,
    MODEL,
    NormalizeFailure,
    NormalizeResult,
    NormalizeSchemaError,
    NormalizedEntry,
    NormalizedSourceRef,
    normalize_entry,
    require_valid,
    validate,
)

RAW = "1 | 阿莫西林胶囊 | 阿莫西林 | 0.5g | bid | 7天"


def _ref(line_no: int = 6) -> NormalizedSourceRef:
    return NormalizedSourceRef(source="外院处方_脱敏样例.xlsx", line_no=line_no)


def _entry(**overrides) -> NormalizedEntry:
    values = dict(
        generic_name="阿莫西林",
        raw_excerpt=RAW,
        source_ref=_ref(),
        confidence_source=DETERMINISTIC,
        form="胶囊",
        dose_value=500.0,
        dose_unit="mg",
        dose_original="0.5g",
        freq_code="bid",
        freq_original="bid",
        course_days=7.0,
        course_label=COURSE_FINITE,
        course_original="7天",
        route="口服",
        source_org_code="EXT-037",
        normalization_basis={"dose_value": "阿拉伯数字：0.5"},
        parse_warnings=[],
    )
    values.update(overrides)
    return NormalizedEntry(**values)


def test_valid_entry_passes_validate() -> None:
    assert validate(_entry()) == []
    require_valid(_entry())


def test_invalid_combinations_fail() -> None:
    assert any("剂量单位为空" in error for error in validate(_entry(dose_unit="")))
    assert any("剂量值为空" in error for error in validate(_entry(dose_value=None)))
    assert any("非正数" in error for error in validate(_entry(dose_value=0)))
    assert any("不在已知取值域" in error for error in validate(_entry(freq_code="UNKNOWN")))
    assert any("频次判不出" in error for error in validate(_entry(freq_code="")))
    assert any("通用名为空" in error for error in validate(_entry(generic_name="")))
    assert any("原文片段为空" in error for error in validate(_entry(raw_excerpt="")))


def test_require_valid_raises_on_illegal_combination() -> None:
    with pytest.raises(NormalizeSchemaError):
        require_valid(_entry(dose_value=1.0, dose_unit=""))


def test_confidence_source_has_three_distinct_values() -> None:
    assert CONFIDENCE_SOURCES == (DETERMINISTIC, MODEL, HYBRID)
    for source in CONFIDENCE_SOURCES:
        assert validate(_entry(confidence_source=source)) == []
    assert any("置信度来源" in error for error in validate(_entry(confidence_source="凭感觉")))


def test_normalize_failure_record_is_queryable() -> None:
    result = NormalizeResult()
    failure = NormalizeFailure(
        reason="剂量表述无法解析为确定数值",
        raw="剂量适量 qd 7天",
        source_ref=_ref(9),
        field="dose_value",
    )
    result.add_failure(failure)
    payload = result.failures[0].as_dict()
    assert payload["reason"] == failure.reason
    assert payload["raw"] == "剂量适量 qd 7天"
    assert payload["source_ref"] == {"source": "外院处方_脱敏样例.xlsx", "line_no": 9}
    assert payload["field"] == "dose_value"
    assert result.counts == {"success": 0, "failed": 1}
    with pytest.raises(NormalizeSchemaError):
        result.add_failure(NormalizeFailure(reason="", raw="x", source_ref=_ref()))


def test_normalize_result_rejects_illegal_entry() -> None:
    result = NormalizeResult()
    with pytest.raises(NormalizeSchemaError):
        result.add_entry(_entry(dose_unit=""))


def test_normalize_entry_success_keeps_source_and_basis() -> None:
    med = MedicationEntry(
        generic_name="阿莫西林",
        drug_name="阿莫仙胶囊",
        dose_value="0.5",
        dose_unit="g",
        freq_code="bid",
        days="7天",
        route="口服",
        source_org_code="EXT-037",
        raw_text=RAW,
        source_ref=SourceRef(file="外院处方_脱敏样例.xlsx", line_no=6),
    )
    normalized = normalize_entry(med)
    assert isinstance(normalized, NormalizedEntry)
    assert normalized.generic_name == "阿莫西林"
    assert normalized.dose_value == 500.0
    assert normalized.dose_unit == "mg"
    assert normalized.dose_original == "0.5"
    assert normalized.freq_code == "bid"
    assert normalized.course_days == 7.0
    assert normalized.source_ref.source == "外院处方_脱敏样例.xlsx"
    assert normalized.source_ref.line_no == 6
    assert normalized.raw_excerpt == RAW
    assert normalized.normalization_basis["dose_unit"].startswith("单位换算")
    assert validate(normalized) == []


def test_normalize_entry_failure_never_defaults_dose_or_freq() -> None:
    med = MedicationEntry(
        generic_name="阿莫西林",
        dose_value="适量",
        dose_unit="g",
        freq_code="bid",
        days="7天",
        raw_text="2 | 阿莫西林胶囊 | 阿莫西林 | 适量 | bid | 7天",
        source_ref=SourceRef(file="外院处方_脱敏样例.xlsx", line_no=7),
    )
    failure = normalize_entry(med)
    assert isinstance(failure, NormalizeFailure)
    assert failure.field == "dose_value"
    assert failure.reason
    assert failure.source_ref.line_no == 7
    assert not hasattr(failure, "dose_value")
    assert not hasattr(failure, "freq_code")


def test_confidence_source_is_propagated_by_caller() -> None:
    med = MedicationEntry(
        generic_name="阿莫西林",
        dose_value="0.5",
        dose_unit="g",
        freq_code="bid",
        days="7天",
        raw_text=RAW,
        source_ref=SourceRef(file="外院处方_脱敏样例.xlsx", line_no=6),
    )
    for source in CONFIDENCE_SOURCES:
        normalized = normalize_entry(med, confidence_source=source)
        assert isinstance(normalized, NormalizedEntry)
        assert normalized.confidence_source == source
