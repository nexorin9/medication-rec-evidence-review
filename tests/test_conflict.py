"""C2 跨机构剂量冲突：等价不报、真冲突出候选、双方证据齐全、拒绝自动绑定。"""

from __future__ import annotations

import pytest

from rxrec.adapters.base import MedicationEntry, SourceRef
from rxrec.normalize.ambiguity import (
    DEFAULT_DOSE_CONFLICT_RATIO,
    detect_ambiguity,
    evaluate_dose_conflict,
    evaluate_dose_conflict_candidates,
    get_dose_conflict_ratio,
)


def _entry(
    org: str,
    file: str,
    line_no: int,
    dose: str,
    unit: str,
    freq: str,
    *,
    generic: str = "阿莫西林",
    drug: str = "阿莫西林胶囊",
    spec: str = "0.25g",
) -> MedicationEntry:
    raw = f"{line_no} | {drug} | {generic} | {dose}{unit} | {freq} | 7天"
    return MedicationEntry(
        generic_name=generic,
        drug_name=drug,
        spec=spec,
        dose_value=dose,
        dose_unit=unit,
        freq_code=freq,
        days="7天",
        source_org_code=org,
        raw_text=raw,
        source_ref=SourceRef(file=file, line_no=line_no),
    )


def test_equivalent_unit_writing_is_not_reported() -> None:
    entries = [
        _entry("EXT-037", "外院处方.csv", 2, "0.5", "g", "bid"),
        _entry("LOCAL", "本院医嘱.csv", 3, "500", "mg", "bid"),
    ]
    assert evaluate_dose_conflict_candidates(entries) == []
    assert evaluate_dose_conflict(entries) == []


def test_true_conflict_reports_candidate_with_manual_review_flag() -> None:
    entries = [
        _entry("EXT-037", "外院处方.csv", 2, "0.5", "g", "bid"),
        _entry("LOCAL", "本院医嘱.csv", 3, "0.25", "g", "qd"),
    ]
    candidates = evaluate_dose_conflict_candidates(entries)
    assert len(candidates) == 1
    candidate = candidates[0]
    finding = candidate.finding
    assert finding.finding_id.startswith("F-C2-")
    assert finding.verdict == "flagged"
    assert finding.basis_rule_id == "C2"
    assert finding.basis_doc == "国卫办医发〔2018〕14号"
    assert finding.basis_clause == "第十五条（一）3"
    assert candidate.needs_manual_review is True
    assert "needs_manual_review=true" in finding.suggestion_draft
    assert "人工复核" in finding.suggestion_draft
    assert candidate.severity_level == finding.severity == "high"
    assert candidate.ratio == pytest.approx(0.5)


def test_both_sides_have_evidence_refs_and_normalization_basis() -> None:
    entries = [
        _entry("EXT-037", "外院处方.csv", 2, "0.5", "g", "bid"),
        _entry("LOCAL", "本院医嘱.csv", 3, "0.25", "g", "qd"),
    ]
    candidate = evaluate_dose_conflict_candidates(entries)[0]
    refs = candidate.finding.evidence_refs
    assert len(refs) == 2
    assert [ref.source for ref in refs] == ["外院处方.csv", "本院医嘱.csv"]
    assert [ref.line_no for ref in refs] == [2, 3]
    for ref in refs:
        raw_line = entries[0].raw_text if ref.source == "外院处方.csv" else entries[1].raw_text
        assert ref.excerpt in raw_line
        assert ref.field
    assert "归一依据" in candidate.finding.suggestion_draft
    assert candidate.finding.source_org_codes == ["EXT-037", "LOCAL"]


def test_threshold_boundary_severity(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = [
        _entry("EXT-037", "外院处方.csv", 2, "0.5", "g", "bid"),
        _entry("LOCAL", "本院医嘱.csv", 3, "0.45", "g", "bid"),
    ]
    monkeypatch.delenv("RXREC_DOSE_CONFLICT_RATIO", raising=False)
    assert get_dose_conflict_ratio() == DEFAULT_DOSE_CONFLICT_RATIO
    within = evaluate_dose_conflict_candidates(entries)[0]
    assert within.severity_level == "medium"

    monkeypatch.setenv("RXREC_DOSE_CONFLICT_RATIO", "0.05")
    outside = evaluate_dose_conflict_candidates(entries)[0]
    assert outside.severity_level == "high"


def test_ambiguous_code_refuses_auto_binding() -> None:
    entries = [
        _entry(
            "EXT-037", "外院处方.csv", 2, "10", "IU", "qd",
            generic="胰岛素", drug="胰岛素注射液", spec="人胰岛素",
        ),
        _entry(
            "LOCAL", "本院医嘱.csv", 3, "12", "IU", "qd",
            generic="胰岛素", drug="胰岛素注射液", spec="胰岛素类似物",
        ),
    ]
    status, reason = detect_ambiguity(entries[0])
    assert status == "ambiguous"
    assert "拒绝自动绑定" in reason
    candidates = evaluate_dose_conflict_candidates(entries)
    assert len(candidates) == 1
    assert candidates[0].finding.verdict == "undecidable"
    assert candidates[0].needs_manual_review is True
    assert "拒绝自动绑定" in candidates[0].finding.suggestion_draft
    assert candidates[0].finding.finding_id.startswith("F-C2-")


def test_undecidable_dose_refuses_instead_of_defaulting() -> None:
    entries = [
        _entry("EXT-037", "外院处方.csv", 2, "0.5", "g", "bid"),
        _entry("LOCAL", "本院医嘱.csv", 3, "适量", "g", "bid"),
    ]
    candidates = evaluate_dose_conflict_candidates(entries)
    assert len(candidates) == 1
    assert candidates[0].finding.verdict == "undecidable"
    assert "剂量判不出" in candidates[0].finding.suggestion_draft
    assert "0mg" not in candidates[0].finding.dose


def test_same_org_is_not_cross_org_conflict() -> None:
    entries = [
        _entry("LOCAL", "本院医嘱.csv", 2, "0.5", "g", "bid"),
        _entry("LOCAL", "本院医嘱.csv", 3, "0.25", "g", "qd"),
    ]
    assert evaluate_dose_conflict_candidates(entries) == []
