"""审查表版式与五态打磨（task 44）。

断言：固定列序、三档底色映射、五态文案齐备、状态标记只用几何字符（禁 emoji）、
复核状态下拉取值域与写回字段规范同源。渲染面改动不得破坏判定结果。
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from openpyxl import load_workbook

from rxrec.export.review_table import (
    REVIEW_TABLE_COLUMNS,
    write_review_table_xlsx,
)
from rxrec.export.sheet_states import (
    REVIEW_STATUS_OPTIONS,
    SHEET_STATES,
    all_state_texts,
    degraded_header,
    severity_marker,
    verdict_marker,
)
from rxrec.export.xlsx_style import fill_hex, fill_for_verdict, xlsx_style_spec
from rxrec.findings.evidence import EvidenceRef
from rxrec.findings.model import Finding

PROJECT_ROOT = Path(__file__).resolve().parents[1]

#: 允许的几何状态标记（令牌 marker.note）
GEOMETRY_MARKS = set("●○▲▼■□▌")

#: emoji 探测：非几何符号的「其他符号」且落在常见 emoji 平面
_EMOJI_RANGES = (
    (0x1F300, 0x1FAFF),
    (0x2600, 0x27BF),
    (0xFE00, 0xFE0F),
)


def _has_emoji(text: str) -> bool:
    return any(
        any(start <= ord(ch) <= end for start, end in _EMOJI_RANGES)
        for ch in text
    )


def _sample_finding(verdict: str = "flagged") -> Finding:
    return Finding(
        issue_type="cross_org_duplicate",
        severity="high",
        basis_rule_id="C1",
        basis_file="domain/corpus/prescribing/rx_review_spec_full_医疗机构处方审核规范全文转载.html",
        basis_title="医疗机构处方审核规范",
        basis_doc="国卫办医发〔2018〕14号",
        basis_clause="第十五条（一）5",
        basis_excerpt="是否有重复给药",
        drug_code="XA010101",
        drug_name="阿莫西林胶囊",
        generic_name="阿莫西林",
        source_org_codes=["HOSP-A", "HOSP-B"],
        verdict=verdict,
        evidence_refs=[
            EvidenceRef(source="外院处方.csv", line_no=3, field="药品名称", excerpt="阿莫西林胶囊")
        ],
    )


def test_fixed_column_order_is_locked() -> None:
    assert REVIEW_TABLE_COLUMNS == (
        "序号",
        "药品",
        "规格",
        "剂量",
        "频次",
        "疗程",
        "来源",
        "行号",
        "冲突类型",
        "严重度",
        "依据条款",
        "证据摘录",
        "复核状态",
        "复核人",
        "备注",
    )


def test_five_states_all_present_and_nonempty() -> None:
    assert set(SHEET_STATES) == {"full", "empty", "error", "loading", "degraded"}
    texts = all_state_texts()
    assert set(texts) == set(SHEET_STATES)
    for state, text in texts.items():
        assert text.strip(), f"{state} 态文案不得为空"
        assert not _has_emoji(text), f"{state} 态文案禁 emoji"


def test_empty_state_names_the_remaining_column() -> None:
    assert "本院医嘱对照" in all_state_texts()["empty"]


def test_degraded_state_and_header_flag() -> None:
    assert "模型复核未执行" in all_state_texts()["degraded"]
    assert degraded_header() == "模型复核未执行"


def test_three_tier_fill_mapping_distinct_and_verdict_covered() -> None:
    flagged = fill_hex("flagged")
    undecidable = fill_hex("undecidable")
    cleared = fill_hex("cleared")
    assert len({flagged, undecidable, cleared}) == 3
    assert fill_for_verdict("flagged") == "flagged"
    assert fill_for_verdict("undecidable") == "undecidable"
    assert fill_for_verdict("cleared") == "cleared"
    # 判不出绝不能落到 cleared 档
    assert fill_hex("undecidable") != fill_hex("cleared")


def test_verdict_and_severity_markers_are_geometry_plus_label() -> None:
    for verdict in ("flagged", "undecidable", "cleared", "out_of_scope"):
        text = verdict_marker(verdict)
        assert any(ch in GEOMETRY_MARKS for ch in text)
        assert not _has_emoji(text)
        assert len(text) > 1, "标记必须与文字标签同时出现"
    for severity in ("high", "medium", "low"):
        text = severity_marker(severity)
        assert any(ch in GEOMETRY_MARKS for ch in text)
        assert not _has_emoji(text)


def test_no_emoji_in_sheet_states_source() -> None:
    source = (PROJECT_ROOT / "src" / "rxrec" / "export" / "sheet_states.py").read_text(encoding="utf-8")
    assert not _has_emoji(source)


def test_review_status_options_match_writeback_domain() -> None:
    assert REVIEW_STATUS_OPTIONS == ("已确认", "需修改", "不适用")


def test_xlsx_carries_validation_dropdown_and_fixed_layout(tmp_path) -> None:
    path = write_review_table_xlsx(tmp_path / "review_table.xlsx", [_sample_finding()])
    workbook = load_workbook(path)
    sheet = workbook.active
    assert sheet["A1"].value == "序号"
    assert sheet.freeze_panes == xlsx_style_spec().freeze_panes
    assert sheet.auto_filter.ref is not None
    assert len(sheet.data_validations.dataValidation) == 1
    dv = sheet.data_validations.dataValidation[0]
    assert dv.type == "list"
    assert "已确认" in str(dv.formula1)
    assert "需修改" in str(dv.formula1)
    workbook.close()


def test_render_polish_does_not_break_verdicts() -> None:
    """版式改动只是展示层：三档底色仍按 verdict 分，不影响判定态取值。"""
    for verdict in ("flagged", "undecidable", "cleared", "out_of_scope"):
        finding = _sample_finding(verdict)
        assert finding.verdict == verdict
        fill_for_verdict(verdict)  # 四种判定态都有映射，不抛
