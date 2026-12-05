"""三路取数共用结构的契约测试。

覆盖：契约四要素齐全、字段类型一致、行号锚点非负、unmapped 计数可核对、
error 级告警必须显式失败。
"""

from __future__ import annotations

import pytest

from rxrec.adapters.base import (
    BatchParseResult,
    CONTRACT_ELEMENTS,
    MedicationEntry,
    ParseLevel,
    ParseWarning,
    SourceRef,
    UnmappedCounts,
    fail_on_errors,
    has_error,
    unmapped_counts,
    validate_entry,
    validate_result,
)
from rxrec.engine.errors import ParseError


def _entry(route: str, line_no: int = 1, **overrides: object) -> MedicationEntry:
    base = dict(
        drug_code="XA01",
        drug_name="阿莫西林胶囊",
        generic_name="阿莫西林",
        spec="0.25g",
        strength="0.25g",
        dose_value="0.5",
        dose_unit="g",
        freq_code="tid",
        route="口服",
        start_date="2026-11-18",
        days="5",
        source_org_code="EXT-037",
        source_type=route,
        raw_text="阿莫西林胶囊 | 0.25g | tid",
        source_ref=SourceRef(file=route, line_no=line_no),
    )
    base.update(overrides)
    return MedicationEntry(**base)  # type: ignore[arg-type]


def test_contract_elements_are_the_four_identified_fields() -> None:
    assert CONTRACT_ELEMENTS == ("source_org_code", "source_type", "raw_text", "source_ref")


@pytest.mark.parametrize("route", ["regional_http", "his_view", "file_drop"])
def test_three_routes_share_same_structure_and_types(route: str) -> None:
    entry = _entry(route, line_no=3)
    as_dict = entry.as_dict()

    # 字段齐全：统一结构对每个字段都有值（空串也是合法占位，但字段必须存在）
    for field_name in (
        "drug_code", "drug_name", "generic_name", "spec", "strength",
        "dose_value", "dose_unit", "freq_code", "route", "start_date", "days",
        "source_org_code", "source_type", "raw_text", "source_ref",
    ):
        assert field_name in as_dict

    # 类型一致：三路同一字段类型完全相同
    for value in as_dict.values():
        assert isinstance(value, (str, dict))
    assert isinstance(as_dict["source_ref"], dict)
    assert isinstance(as_dict["source_ref"]["line_no"], int)
    assert as_dict["source_ref"]["line_no"] >= 0, "行号锚点必须非负"

    # 契约四要素校验通过
    assert validate_entry(entry) == []


def test_validate_entry_reports_each_missing_element() -> None:
    bad = _entry(
        "regional_http",
        line_no=-1,
        source_org_code="  ",
        source_type="",
        raw_text="   ",
    )
    problems = validate_entry(bad)
    assert any("source_org_code" in p for p in problems)
    assert any("source_type" in p for p in problems)
    assert any("raw_text" in p for p in problems)
    assert any("line_no" in p for p in problems)

    result = BatchParseResult(entries=[bad])
    assert any("条目 0" in p for p in validate_result(result))
    assert validate_result(BatchParseResult(entries=[_entry("file_drop")])) == []


def test_unmapped_counts_can_be_checked_against_entries() -> None:
    entries = [
        _entry("regional_http"),                                   # 齐全
        _entry("his_view", drug_code="", source_org_code=""),      # 缺两键
        _entry("file_drop", generic_name=""),                      # 通用名为空，不计未映射
    ]
    result = BatchParseResult(entries=entries)

    counts = unmapped_counts(result, patient_ref="PX-2026-0011")
    assert isinstance(counts, UnmappedCounts)
    assert counts.total_entries == 3
    assert counts.drug_code_missing == 1
    assert counts.source_org_code_missing == 1
    assert counts.patient_ref_missing == 0
    assert counts.binding_incomplete == 1
    assert counts.generic_unmapped == 0  # 有通用名的两条都已有 drug_code

    # 缺 patient_ref 时三键计数按条目数守恒
    without_patient = unmapped_counts(result)
    assert without_patient.patient_ref_missing == 3
    assert without_patient.binding_incomplete == 3


def test_unmapped_counts_uses_injected_dictionary() -> None:
    result = BatchParseResult(entries=[_entry("regional_http", generic_name="阿莫西林")])
    known = {"阿莫西林": "XA01"}
    counts = unmapped_counts(
        result,
        patient_ref="PX-1",
        generic_to_code=lambda name: known.get(name, ""),
    )
    assert counts.generic_unmapped == 0

    counts_unknown = unmapped_counts(
        result,
        patient_ref="PX-1",
        generic_to_code=lambda _name: "",
    )
    assert counts_unknown.generic_unmapped == 1
    assert counts_unknown.as_dict()["generic_unmapped"] == 1


def test_error_level_warning_fails_explicitly() -> None:
    result = BatchParseResult(
        warnings=[
            ParseWarning(ParseLevel.INFO, "f.csv", "blank_row", "空行"),
            ParseWarning(ParseLevel.WARNING, "f.csv", "repeated_header", "重复表头"),
        ]
    )
    assert has_error(result) is False
    fail_on_errors(result)  # 不抛

    result.warnings.append(
        ParseWarning(ParseLevel.ERROR, "f.csv", "row_unusable", "无法归属", line_no=7)
    )
    assert has_error(result) is True
    with pytest.raises(ParseError) as excinfo:
        fail_on_errors(result)
    message = str(excinfo.value)
    assert "row_unusable" in message
    assert "f.csv 第 7 行" in message
    assert "已中止" in message
