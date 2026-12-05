"""确定性判定内核自检：每条可判定规则正反用例 + 判不了清单 + 非法输入不崩。

内核只接受外置字典 / 规则表 / 结构化字段，不调用模型、不凭记忆生成结论。
"""

from __future__ import annotations

from rxrec.adapters.base import BatchParseResult, MedicationEntry, SourceRef
from rxrec.findings.model import VERDICTS
from rxrec.rules.engine import (
    check_allergy_intersection,
    check_days_limit,
    check_dosage_form_route,
    check_drug_count,
    check_generic_code_mapping,
    check_insurance_code,
    check_required_fields,
    check_skin_test,
    check_special_drug_limit,
    check_vague_wording,
    evaluate_cross_org_dose_conflict,
    evaluate_findings,
    evaluate_undecidable,
    map_generic_name_to_code,
    normalize_ingredient,
    validate_medical_insurance_code,
)
from rxrec.rules.table import UNDECIDABLE_RULES

# 合法 23 位西药编码：X + 类别码(1字母+2数字+2字母) + 名称码(4位) + 其余(13位)
VALID_CODE = "X" + "C09AA" + "ABCD" + "A1B2C3D4E5F6G"
OTHER_CODE = "X" + "C09AA" + "WXYZ" + "A1B2C3D4E5F6G"


def _raw_line(entry: MedicationEntry) -> str:
    return " | ".join(
        str(value)
        for value in (
            entry.drug_code, entry.drug_name, entry.generic_name, entry.spec, entry.dose_value,
            entry.dose_unit, entry.freq_code, entry.route, entry.days,
        )
        if value
    )


def make_entry(**kwargs) -> MedicationEntry:
    base: dict[str, object] = {
        "drug_name": "阿莫西林胶囊",
        "generic_name": "阿莫西林",
        "spec": "0.25g*24粒",
        "dose_value": "0.5",
        "dose_unit": "g",
        "freq_code": "bid",
        "route": "口服",
        "days": "7",
        "source_org_code": "ORG-A",
        "source_type": "test",
        "source_ref": SourceRef(file="a.csv", line_no=2),
    }
    base.update(kwargs)
    entry = MedicationEntry(**base)  # type: ignore[arg-type]
    if "raw_text" not in kwargs:
        entry.raw_text = _raw_line(entry)
    return entry


def make_batch(entries: list[MedicationEntry]) -> BatchParseResult:
    batch = BatchParseResult(entries=entries)
    for entry in entries:
        if entry.source_ref.file and entry.source_ref.line_no:
            batch.index.add(entry.source_ref.file, entry.source_ref.line_no, entry.raw_text or _raw_line(entry))
    return batch


def _assert_finding_shape(finding, *, rule_id: str | None = None) -> None:
    assert finding.verdict in VERDICTS
    assert finding.basis_rule_id and finding.basis_doc and finding.basis_clause
    assert finding.basis_file and finding.basis_title and finding.basis_excerpt
    assert finding.evidence_refs, "每条判定都要带行号级证据"
    for ref in finding.evidence_refs:
        assert ref.source and ref.line_no >= 0 and ref.field and ref.excerpt
    if rule_id is not None:
        assert finding.basis_rule_id == rule_id


# ---------------------------------------------------------------------------
# 编码类
# ---------------------------------------------------------------------------


def test_insurance_code_structure_valid_and_invalid() -> None:
    ok = validate_medical_insurance_code(VALID_CODE)
    assert ok.valid and ok.parts["药品识别码"] == "X"
    assert ok.parts["药品类别码"] == "C09AA"
    assert ok.parts["药品名称码"] == "ABCD"
    assert not validate_medical_insurance_code(VALID_CODE[:-1]).valid
    assert not validate_medical_insurance_code("Y" + VALID_CODE[1:]).valid
    assert not validate_medical_insurance_code("X" + "C9AA" + VALID_CODE[6:]).valid


def test_insurance_code_chapter_belonging_uses_external_table() -> None:
    assert validate_medical_insurance_code(VALID_CODE, valid_chapters={"C"}).valid
    result = validate_medical_insurance_code(VALID_CODE, valid_chapters={"A"})
    assert not result.valid and "章节" in result.reason


def test_generic_name_to_code_mapping_is_dictionary_only() -> None:
    assert map_generic_name_to_code("阿莫西林", None) == ""
    assert map_generic_name_to_code("阿莫西林", {normalize_ingredient("阿莫西林"): VALID_CODE}) == VALID_CODE
    assert map_generic_name_to_code("不存在的药", {normalize_ingredient("阿莫西林"): VALID_CODE}) == ""


def test_e1_insurance_code_rule_positive_and_negative() -> None:
    assert check_insurance_code(make_entry(drug_code=VALID_CODE)).triggered is False
    assert check_insurance_code(make_entry()) is None  # 无编码不判
    invalid = check_insurance_code(make_entry(drug_code="X123"))
    assert invalid is not None and invalid.triggered is True
    findings = evaluate_findings(make_batch([make_entry(drug_code="X123")]))
    assert any(f.basis_rule_id == "E1" for f in findings)
    _assert_finding_shape(next(f for f in findings if f.basis_rule_id == "E1"), rule_id="E1")


def test_e2_generic_code_mapping_rule_positive_and_negative() -> None:
    drug_dict = {normalize_ingredient("阿莫西林"): VALID_CODE}
    assert check_generic_code_mapping(make_entry(drug_code=VALID_CODE), drug_dict=drug_dict).triggered is False
    mismatch = check_generic_code_mapping(make_entry(drug_code=OTHER_CODE), drug_dict=drug_dict)
    assert mismatch is not None and mismatch.triggered is True
    missing = check_generic_code_mapping(make_entry(drug_code=VALID_CODE, generic_name="未知药"), drug_dict=drug_dict)
    assert missing is not None and missing.needs_review is True
    assert check_generic_code_mapping(make_entry(drug_code=VALID_CODE)) is None


# ---------------------------------------------------------------------------
# 量限与计数
# ---------------------------------------------------------------------------


def test_d1_days_limit_positive_and_negative() -> None:
    outpatient_over = check_days_limit(make_entry(days="8"), visit_type="门诊")
    assert outpatient_over is not None and outpatient_over.triggered is True
    outpatient_ok = check_days_limit(make_entry(days="7"), visit_type="门诊")
    assert outpatient_ok is not None and outpatient_ok.triggered is False
    emergency_over = check_days_limit(make_entry(days="4"), visit_type="急诊")
    assert emergency_over is not None and emergency_over.triggered is True
    emergency_ok = check_days_limit(make_entry(days="3"), visit_type="急诊")
    assert emergency_ok is not None and emergency_ok.triggered is False
    assert check_days_limit(make_entry(days="30")) is None, "缺就诊类型时不判"


def test_d2_drug_count_positive_and_negative() -> None:
    names = ["阿莫西林", "缬沙坦", "氢氯噻嗪", "氨溴索", "美托洛尔", "二甲双胍"]
    six = [make_entry(generic_name=name, source_ref=SourceRef(file="a.csv", line_no=i + 2)) for i, name in enumerate(names)]
    for entry in six:
        entry.prescription_id = "RX-1"
    result = check_drug_count(six)
    assert result is not None and result.triggered is True
    five = [make_entry(generic_name=name, source_ref=SourceRef(file="a.csv", line_no=i + 2)) for i, name in enumerate(names[:5])]
    for entry in five:
        entry.prescription_id = "RX-1"
    limited = check_drug_count(five)
    assert limited is not None and limited.triggered is False
    plain = [make_entry(generic_name=name) for name in names]
    assert check_drug_count(plain) is None, "缺处方号时不判"


def test_d3_vague_wording_positive_and_negative() -> None:
    vague = make_entry(raw_text="阿莫西林胶囊 | 剂量遵医嘱 | 7")
    result = check_vague_wording(vague)
    assert result is not None and result.triggered is True
    assert "遵医嘱" in result.message
    clean = check_vague_wording(make_entry())
    assert clean is not None and clean.triggered is False


def test_d4_d5_required_fields_positive_and_negative() -> None:
    missing_dose = check_required_fields(make_entry(dose_value=""))
    assert missing_dose is not None and missing_dose.triggered is True and missing_dose.rule_id == "D4"
    entry = make_entry()
    entry.diagnosis = ""
    missing_diagnosis = check_required_fields(entry)
    assert missing_diagnosis is not None and missing_diagnosis.triggered is True
    assert missing_diagnosis.rule_id == "D5"
    complete = check_required_fields(make_entry())
    assert complete is not None and complete.triggered is False


def test_d6_special_drug_limit_positive_and_negative() -> None:
    morphine = make_entry(drug_name="吗啡注射液", generic_name="吗啡", spec="10mg*1支", days="5")
    over = check_special_drug_limit(morphine, visit_type="门诊")
    assert over is not None and over.triggered is True
    ok = check_special_drug_limit(make_entry(drug_name="吗啡注射液", generic_name="吗啡", spec="10mg*1支", days="1"), visit_type="门诊")
    assert ok is not None and ok.triggered is False
    assert check_special_drug_limit(make_entry()) is None, "非特殊药品不判"


# ---------------------------------------------------------------------------
# 成分交集 / 皮试 / 剂型途径
# ---------------------------------------------------------------------------


def test_a1_allergy_intersection_positive_and_negative() -> None:
    hit = check_allergy_intersection(make_entry(), allergens=("阿莫西林",))
    assert hit is not None and hit.triggered is True
    miss = check_allergy_intersection(make_entry(), allergens=("青霉素",))
    assert miss is not None and miss.triggered is False
    assert check_allergy_intersection(make_entry()) is None, "无过敏史输入不判"


def test_s2_skin_test_positive_and_negative() -> None:
    missing = check_skin_test(make_entry(), skin_test_drugs=("阿莫西林",))
    assert missing is not None and missing.triggered is True
    recorded = make_entry()
    recorded.skin_test_result = "阴性"
    checked = check_skin_test(recorded, skin_test_drugs=("阿莫西林",))
    assert checked is not None and checked.triggered is False
    assert check_skin_test(make_entry()) is None, "皮试清单未接入时不判"


def test_f1_dosage_form_route_positive_and_negative() -> None:
    form_dict = {"胶囊": ("口服",)}
    mismatch = check_dosage_form_route(make_entry(route="外用"), form_route_dict=form_dict)
    assert mismatch is not None and mismatch.triggered is True
    match = check_dosage_form_route(make_entry(route="口服"), form_route_dict=form_dict)
    assert match is not None and match.triggered is False
    assert check_dosage_form_route(make_entry()) is None, "字典未接入时不判"


# ---------------------------------------------------------------------------
# C1 / C2
# ---------------------------------------------------------------------------


def test_c1_cross_org_duplicate_positive_and_negative() -> None:
    ext = make_entry(source_org_code="EXT", source_ref=SourceRef(file="a.csv", line_no=2))
    local = make_entry(source_org_code="LOCAL", source_ref=SourceRef(file="b.csv", line_no=3))
    findings = evaluate_findings(make_batch([ext, local]))
    assert len(findings) == 1 and findings[0].basis_rule_id == "C1"
    assert findings[0].verdict == "flagged"
    _assert_finding_shape(findings[0], rule_id="C1")

    same_org = [make_entry(source_org_code="SAME", source_ref=SourceRef(file="a.csv", line_no=2)),
                make_entry(source_org_code="SAME", source_ref=SourceRef(file="b.csv", line_no=3))]
    assert evaluate_findings(make_batch(same_org)) == []


def test_c2_cross_org_dose_conflict_is_candidate_only() -> None:
    ext = make_entry(source_org_code="EXT", source_ref=SourceRef(file="a.csv", line_no=2), dose_value="0.5")
    local = make_entry(source_org_code="LOCAL", source_ref=SourceRef(file="b.csv", line_no=3), dose_value="1.0")
    findings = evaluate_cross_org_dose_conflict(make_batch([ext, local]))
    assert len(findings) == 1 and findings[0].basis_rule_id == "C2"
    assert "候选" in findings[0].suggestion_draft
    _assert_finding_shape(findings[0], rule_id="C2")

    same_dose = [make_entry(source_org_code="EXT", source_ref=SourceRef(file="a.csv", line_no=2)),
                 make_entry(source_org_code="LOCAL", source_ref=SourceRef(file="b.csv", line_no=3))]
    assert evaluate_cross_org_dose_conflict(make_batch(same_dose)) == []


# ---------------------------------------------------------------------------
# 判不了清单与非法输入
# ---------------------------------------------------------------------------


def test_undecidable_rules_never_become_cleared() -> None:
    batch = make_batch([make_entry()])
    batch.include_undecidable = True
    findings = evaluate_findings(batch)
    undecidable = [f for f in findings if f.basis_rule_id in {r.rule_id for r in UNDECIDABLE_RULES}]
    assert len(undecidable) == 6
    assert all(f.verdict == "undecidable" for f in undecidable)
    assert all(f.verdict != "cleared" for f in findings)
    for finding in undecidable:
        _assert_finding_shape(finding)

    standalone = evaluate_undecidable(batch)
    assert len(standalone) == 6
    assert all(f.verdict == "undecidable" for f in standalone)


def test_illegal_inputs_do_not_crash() -> None:
    # 空剂量
    empty_dose = make_batch([make_entry(dose_value="", dose_unit="")])
    findings = evaluate_findings(empty_dose)
    assert any(f.basis_rule_id == "D4" for f in findings)

    # 非数字剂量：交人工，不崩溃、不冒充命中
    non_numeric = make_entry(days="abc")
    non_numeric.visit_type = "门诊"
    result = check_days_limit(non_numeric)
    assert result is not None and result.needs_review is True
    findings = evaluate_findings(make_batch([non_numeric]))
    assert all(f.verdict in VERDICTS for f in findings)

    # 缺行号：证据标可疑，判定落 undecidable
    no_line = make_entry(days="10", source_ref=SourceRef(file="a.csv", line_no=0))
    no_line.visit_type = "门诊"
    findings = evaluate_findings(make_batch([no_line]))
    assert findings
    assert any(ref.evidence_unverified for f in findings for ref in f.evidence_refs)
    assert all(f.verdict != "cleared" for f in findings)


def test_every_flagged_finding_has_basis_and_evidence() -> None:
    batch = make_batch([
        make_entry(drug_code="X123", source_ref=SourceRef(file="a.csv", line_no=2)),
        make_entry(drug_name="吗啡注射液", generic_name="吗啡", spec="10mg*1支", days="5",
                   source_ref=SourceRef(file="b.csv", line_no=3)),
    ])
    batch.entries[1].visit_type = "门诊"
    findings = evaluate_findings(batch)
    assert findings
    for finding in findings:
        _assert_finding_shape(finding)
