"""规则表自检：依据三字段、判不了清单、rule_id 唯一、与 spec §4 对齐。

依据文件必须真实存在；没依据的经验项只能在待确认清单，不能混进硬规则。
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from rxrec.rules import table

ROUND_ROOT = Path(__file__).resolve().parents[2]


def test_ruleset_version_bumped() -> None:
    assert table.RULESET_VERSION == "2026.11.18-2"


def test_every_hard_rule_has_full_basis() -> None:
    assert table.RULES
    for rule in table.RULES:
        for field_name in ("basis_file", "basis_title", "basis_doc", "basis_clause", "basis_excerpt"):
            value = getattr(rule, field_name)
            assert isinstance(value, str) and value.strip(), (
                f"{rule.rule_id} 的 {field_name} 为空"
            )
        assert rule.operator.strip(), f"{rule.rule_id} 的判定算子为空"
        assert rule.severity.strip(), f"{rule.rule_id} 的严重度为空"
        assert "经验推断" not in rule.decidability, f"{rule.rule_id} 是经验推断，不能进硬规则"


def test_basis_files_really_exist_on_disk() -> None:
    """条款可以回查：依据文件必须是 domain 资产里真实存在的路径。"""
    for rule in (*table.RULES, *table.UNDECIDABLE_RULES):
        path = ROUND_ROOT / rule.basis_file
        assert path.exists(), f"{rule.rule_id} 的依据文件不存在：{rule.basis_file}"


def test_pending_rules_are_explicitly_empirical() -> None:
    assert table.PENDING_RULES
    for rule in table.PENDING_RULES:
        assert "经验推断" in rule.decidability
        assert not rule.basis_file and not rule.basis_doc and not rule.basis_clause


def test_undecidable_rules_are_exactly_six_and_all_undecidable() -> None:
    undecidable = table.UNDECIDABLE_RULES
    assert len(undecidable) == 6
    assert {rule.rule_id for rule in undecidable} == {"S1", "S5b", "S6", "S8", "N8", "S1P"}
    for rule in undecidable:
        assert rule.decidability == "判不了", f"{rule.rule_id} 可判定性写错了"
        assert rule.basis_clause == "第六条"
        assert "人工审核" in rule.basis_excerpt
        assert "人工审核" in rule.operator


def test_rule_ids_are_unique_across_all_lists() -> None:
    ids = [rule.rule_id for rule in (*table.RULES, *table.PENDING_RULES, *table.UNDECIDABLE_RULES)]
    duplicates = [key for key, count in Counter(ids).items() if count > 1]
    assert duplicates == []


def test_get_rule_covers_every_list() -> None:
    for rule in (*table.RULES, *table.PENDING_RULES, *table.UNDECIDABLE_RULES):
        assert table.get_rule(rule.rule_id) is rule


def test_ruleset_fingerprint_is_stable_and_sixteen_chars() -> None:
    assert table.ruleset_fingerprint() == table.ruleset_fingerprint()
    assert len(table.ruleset_fingerprint()) == 16


def test_rules_align_with_spec_section_four() -> None:
    """spec §4 每一行都要能在规则表找到归属（依据主题 → 规则号）。"""
    hard_ids = {rule.rule_id for rule in table.RULES}
    undecidable_ids = {rule.rule_id for rule in table.UNDECIDABLE_RULES}
    expected_hard = {
        "C1", "C2",                      # 跨机构重复 / 剂量冲突候选
        "D1",                            # 处方总量门限
        "D2",                            # 品种数 > 5
        "D3",                            # 含糊字句
        "D4", "D5",                      # 剂量规格单位缺失 / 诊断缺失
        "D6",                            # 特殊药品量限
        "E1", "E2",                      # 编码结构 / 字典映射
        "A1",                            # 过敏史成分交集
        "S2",                            # 皮试结果判定
        "F1",                            # 剂型与给药途径
    }
    expected_undecidable = {"S1", "S5b", "S6", "S8", "N8", "S1P"}
    assert expected_hard <= hard_ids
    assert expected_undecidable <= undecidable_ids


def test_clause_correction_documents_nine_items() -> None:
    """域规则文件 §1 写七项，官方第十五条（一）是 9 项，以官方为准。"""
    doc = table.__doc__ or ""
    assert "七项" in doc and "9" in doc
    assert "以官方" in doc or "以官方原文" in doc


def test_doc_numbers_come_from_assets_only() -> None:
    docs = {rule.basis_doc for rule in table.RULES}
    assert "国卫办医发〔2018〕14号" in docs
    assert "卫医管发〔2010〕28号" in docs
    assert "医保发〔2019〕55号附件" in docs
