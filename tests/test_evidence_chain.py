"""行号级证据链自检：子串命中、跨行可疑、超长截断、undecidable、批量自检。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from rxrec.adapters.base import (
    TRUNCATION_MARK,
    BatchParseResult,
    MedicationEntry,
    SourceIndex,
    SourceRef,
)
from rxrec.engine.errors import EvidenceMismatchError
from rxrec.findings.evidence import (
    EXCERPT_MAX_LEN,
    build_excerpt,
    build_excerpt_with_flag,
    check_all,
    check_all_verbose,
    make_evidence_ref,
    make_routed_evidence_ref,
    make_unverified_evidence_ref,
    verify_excerpt,
)
from rxrec.findings.model import Finding
from rxrec.rules.engine import evaluate_findings

RAW_LINE = "6 | 盐酸氨溴索口服液 | 氨溴索 | 100ml:0.6g（每毫升含盐酸氨溴索6mg） | 10ml | qd | 7 | 口服"


def _finding(refs) -> Finding:
    return Finding(
        issue_type="test",
        severity="low",
        basis_rule_id="T1",
        basis_file="domain/test.md",
        basis_title="测试依据",
        basis_doc="测试文号",
        basis_clause="第一条",
        basis_excerpt="测试条款",
        drug_code="",
        drug_name="氨溴索",
        generic_name="氨溴索",
        source_org_codes=["ORG"],
        evidence_refs=list(refs),
    )


def _index_with_raw_line(source: str = "f.csv", line_no: int = 6, raw: str = RAW_LINE) -> SourceIndex:
    index = SourceIndex()
    index.add(source, line_no, raw)
    return index


def test_excerpt_is_a_contiguous_substring_of_the_raw_line() -> None:
    excerpt, truncated, unverified = build_excerpt_with_flag(RAW_LINE, "氨溴索")
    assert excerpt in RAW_LINE
    assert truncated is False and unverified is False
    assert build_excerpt(RAW_LINE, "氨溴索") == excerpt
    assert verify_excerpt(RAW_LINE, excerpt)


def test_make_evidence_ref_carries_state_flags_in_as_dict() -> None:
    ref = make_evidence_ref(source="f.csv", line_no=6, field="通用名", raw_line=RAW_LINE, value="氨溴索")
    assert ref.evidence_unverified is False and ref.truncated is False
    payload = ref.as_dict()
    assert payload["source"] == "f.csv" and payload["line_no"] == 6
    assert payload["evidence_unverified"] is False and payload["truncated"] is False
    assert ref.locator == "f.csv:6"


def test_cross_line_value_is_suspicious_not_silently_accepted() -> None:
    """字段跨行：本行只有前缀 → 退回首段并标可疑，不跨行拼接。"""
    cross_line_value = "盐酸氨溴索口服液\n第二行才出现的浓度"
    excerpt, truncated, unverified = build_excerpt_with_flag(RAW_LINE, cross_line_value)
    assert truncated is True and unverified is True
    assert excerpt in RAW_LINE
    assert "\n" not in excerpt


def test_absent_value_raises_with_source_and_line_number() -> None:
    """定位失败必须报出 source 与行号，不静默丢。"""
    with pytest.raises(EvidenceMismatchError) as excinfo:
        make_evidence_ref(
            source="f.csv", line_no=6, field="通用名", raw_line=RAW_LINE, value="完全不存在的药名"
        )
    assert excinfo.value.source == "f.csv"
    assert excinfo.value.line_no == 6


def test_overlong_value_keeps_head_and_is_flagged() -> None:
    long_line = "abc" + "X" * 200 + "def"
    excerpt, truncated, unverified = build_excerpt_with_flag(long_line, long_line, max_len=20)
    assert truncated is True and unverified is True
    assert excerpt in long_line
    assert len(excerpt) <= 20


def test_head_mark_tail_accepted_only_when_still_a_source_substring() -> None:
    """首尾保留写法：整串仍是原文子串才可用，否则退回首段标可疑。"""
    raw = f"前缀 abcdefg{TRUNCATION_MARK}hijklmn 后缀"
    # 字段值中间被加工过，整串不在原文行；但按上限截取的首尾串恰好是原文连续子串
    value = f"abcdefg额外内容{TRUNCATION_MARK}hijklmn"
    excerpt, truncated, unverified = build_excerpt_with_flag(raw, value, max_len=20)
    assert truncated is True and unverified is False
    assert excerpt == f"abcdefg{TRUNCATION_MARK}hijklmn" and excerpt in raw

    raw2 = "前缀 abcdefg 中间被改写 hijklmn 后缀"
    excerpt2, truncated2, unverified2 = build_excerpt_with_flag(raw2, value, max_len=20)
    assert truncated2 is True and unverified2 is True
    assert excerpt2 == "abcdefg" and excerpt2 in raw2


def test_unverified_excerpt_forces_finding_into_undecidable() -> None:
    """定位可疑的证据不能配 flagged——该条必须落 undecidable。"""
    entry = MedicationEntry(
        drug_name="阿莫西林胶囊",
        generic_name="阿莫西林",
        spec="0.25g*24粒",
        dose_value="0.5",
        dose_unit="g",
        freq_code="bid",
        days="10",
        source_org_code="ORG",
        source_ref=SourceRef(file="f.csv", line_no=6),
        raw_text="阿莫西林胶囊 | 0.5g | bid",
    )
    entry.visit_type = "门诊"  # 触发 D1，但原文行里没有天数 10
    batch = BatchParseResult(entries=[entry])
    batch.index.add("f.csv", 6, "阿莫西林胶囊 | 0.5g | bid")

    findings = evaluate_findings(batch)
    assert findings
    assert all(finding.verdict == "undecidable" for finding in findings)
    assert all(ref.evidence_unverified for finding in findings for ref in finding.evidence_refs)


def test_make_unverified_ref_does_not_lose_source_or_line() -> None:
    ref = make_unverified_evidence_ref("f.csv", 6, "days", "10")
    assert ref.evidence_unverified is True
    assert ref.source == "f.csv" and ref.line_no == 6
    assert "10" in ref.excerpt


def test_routed_ref_records_origin_route_in_source() -> None:
    ref = make_routed_evidence_ref(
        route="file_drop", source="f.csv", line_no=6, field="通用名", raw_line=RAW_LINE, value="氨溴索"
    )
    assert ref.source == "file_drop:f.csv"
    assert ref.locator == "file_drop:f.csv:6"
    assert ref.excerpt in RAW_LINE


def test_check_all_verbose_counts_success_suspicious_and_failed() -> None:
    index = _index_with_raw_line()
    good = make_evidence_ref(source="f.csv", line_no=6, field="通用名", raw_line=RAW_LINE, value="氨溴索")
    broken = replace(good, line_no=99)
    suspicious = make_unverified_evidence_ref("f.csv", 6, "days", "不存在的值")

    failures = check_all([_finding([good]), _finding([broken])], index)
    assert failures and any("f.csv" in item and "99" in item for item in failures)
    assert all("期望片段" in item and "实际片段" in item for item in failures)

    stats = check_all_verbose(
        [_finding([good]), _finding([suspicious]), _finding([broken])], index
    )
    assert stats["success"] == 1
    assert stats["suspicious"] == 1
    assert stats["failed"] == 1
    assert len(stats["failures"]) == 1


def test_default_excerpt_length_cap_is_120() -> None:
    assert EXCERPT_MAX_LEN == 120
