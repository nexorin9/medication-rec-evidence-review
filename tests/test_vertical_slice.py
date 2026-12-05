"""端到端竖切：真实形态外院处方 → 第一条带依据判定 → 导出包落盘。

跑的是真实形态输入（多行表头、合并单元格、空行脏行、GB18030 生僻字、超长字段），
不是手写 JSON。断言覆盖：行数守恒、依据条款、摘录是原文行的子串、导出包结构。
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from rxrec.adapters.file_drop import FileDropAdapter, InboxMeta, decode_bytes
from rxrec.cli.main import main, run_assemble
from rxrec.export.findings_jsonl import read_findings_jsonl
from rxrec.export.review_table import REVIEW_TABLE_COLUMNS
from rxrec.findings.evidence import check_all
from rxrec.rules.engine import evaluate_findings
from rxrec.rules.table import get_rule, ruleset_fingerprint

PROJECT_ROOT = Path(__file__).resolve().parents[1]
INBOX = PROJECT_ROOT / "tests" / "samples" / "inbox"
EXTERNAL_FILE = "外院处方_脱敏样例.xlsx"
LOCAL_FILE = "本院医嘱导出.csv"


@pytest.fixture()
def batch():
    return FileDropAdapter(INBOX, InboxMeta.load(INBOX)).fetch()


def test_sample_inbox_contains_real_shaped_inputs() -> None:
    assert (INBOX / EXTERNAL_FILE).exists()
    assert (INBOX / LOCAL_FILE).exists()
    assert (INBOX / "_inbox_meta.json").exists()


def test_local_csv_is_gb18030_encoded_with_rare_chars() -> None:
    raw = (INBOX / LOCAL_FILE).read_bytes()
    text, encoding = decode_bytes(raw, source=LOCAL_FILE)
    assert encoding == "gb18030"
    assert "阿莫西林" in text


def test_external_xlsx_keeps_rare_chars_and_long_field() -> None:
    from openpyxl import load_workbook

    workbook = load_workbook(INBOX / EXTERNAL_FILE)
    sheet = workbook.worksheets[0]
    texts = [str(cell.value or "") for row in sheet.iter_rows() for cell in row]
    assert any("𠮷" in text for text in texts), "生僻字应在样例里保留"
    assert any(len(text) > 64 for text in texts), "超长字段应在样例里保留"
    workbook.close()


def test_row_conservation_every_physical_row_is_accounted_for(batch) -> None:
    for source in batch.sources:
        assert source.parsed_rows + source.noise_rows == source.physical_rows
        assert source.usable
    # 外院：10 行 = 6 条用药 + 1 空行 + 1 分页分隔 + 1 重复表头 + 1（续页数据行）
    external = next(src for src in batch.sources if src.source == EXTERNAL_FILE)
    assert external.physical_rows == 10
    assert external.parsed_rows == 6
    assert external.noise_rows == 4


def test_noise_rows_are_recorded_not_dropped(batch) -> None:
    codes = {warning.code for warning in batch.warnings}
    assert {"blank_row", "page_separator", "repeated_header"} <= codes


def test_merged_cell_value_is_filled_and_its_origin_row_recorded(batch) -> None:
    """合并单元格回填的值属于锚点行，证据必须按锚点行定位。"""
    entries = {entry.drug_name: entry for entry in batch.entries}
    statin = entries["阿托伐他汀钙片"]
    assert statin.route == "口服", "合并单元格的给药途径应回填"
    index = batch.entries.index(statin)
    assert batch.origin_line(index, "route", statin.source_ref.line_no) == 6
    assert statin.source_ref.line_no == 7, "条目自身仍记自己的物理行号"
    assert "给药途径" not in statin.raw_text, "原文行只放物理存在的单元格"


def test_first_verdict_carries_rule_basis_and_line_numbers(batch) -> None:
    findings = evaluate_findings(batch)
    assert len(findings) == 1
    finding = findings[0]
    rule = get_rule("C1")
    assert finding.basis_rule_id == "C1"
    assert finding.basis_doc == "国卫办医发〔2018〕14号"
    assert finding.basis_clause == "第十五条（一）5"
    assert finding.basis_excerpt.startswith("5.是否有重复给药和相互作用情况")
    assert finding.basis_file.endswith("rx_review_spec_full_医疗机构处方审核规范全文转载.html")
    assert finding.severity == rule.severity
    assert finding.generic_name == "阿莫西林"
    assert finding.source_org_codes == ["EXT-037", "LOCAL"]
    assert [ref.source for ref in finding.evidence_refs] == [EXTERNAL_FILE, LOCAL_FILE]
    assert [ref.line_no for ref in finding.evidence_refs] == [6, 2]


def test_every_excerpt_is_a_substring_of_its_source_line(batch) -> None:
    findings = evaluate_findings(batch)
    assert check_all(findings, batch.index) == []
    for finding in findings:
        for ref in finding.evidence_refs:
            raw_line = batch.index.raw_line(ref.source, ref.line_no)
            assert ref.excerpt in raw_line


def test_assemble_writes_export_package(tmp_path: Path) -> None:
    summary = run_assemble(INBOX, tmp_path)
    package = Path(summary["package_dir"])
    assert package.name == "PX-2026-0011-B-20261118-01"
    assert (package / "findings.jsonl").exists()
    assert (package / "review_table.csv").exists()

    rows = read_findings_jsonl(package / "findings.jsonl")
    assert len(rows) == 1
    assert rows[0]["basis_rule_id"] == "C1"
    assert rows[0]["review_status"] == "待确认"

    raw = (package / "review_table.csv").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "审查表必须是 UTF-8 带 BOM，Excel 双击不乱码"
    text = raw.decode("utf-8-sig")
    table = list(csv.reader(text.splitlines()))
    assert tuple(table[0]) == REVIEW_TABLE_COLUMNS
    assert len(table) == 2
    assert table[1][0] == "1"
    assert "第十五条（一）5" in table[1][10]


def test_cli_assemble_runs_and_reports_summary(tmp_path: Path) -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["assemble", "--inbox", str(INBOX), "--out", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "命中 1 条" in result.output
    assert "2 路来源" in result.output
    assert "耗时" in result.output


def test_cli_translates_domain_error_into_one_actionable_line(tmp_path: Path) -> None:
    """缺元信息时报一行可操作的错，而不是栈回溯。"""
    empty_inbox = tmp_path / "empty"
    empty_inbox.mkdir()
    runner = CliRunner()
    result = runner.invoke(main, ["assemble", "--inbox", str(empty_inbox), "--out", str(tmp_path / "out")])
    assert result.exit_code != 0
    assert "不知道这批材料对应哪位患者" in result.output
    assert "Traceback" not in result.output


def test_ruleset_fingerprint_is_stable() -> None:
    assert ruleset_fingerprint() == ruleset_fingerprint()
    assert len(ruleset_fingerprint()) == 16


def test_findings_jsonl_is_machine_readable(tmp_path: Path) -> None:
    summary = run_assemble(INBOX, tmp_path)
    raw = (Path(summary["package_dir"]) / "findings.jsonl").read_text(encoding="utf-8")
    payload = json.loads(raw.splitlines()[0])
    assert payload["evidence_refs"][0]["line_no"] == 6
    assert payload["evidence_refs"][0]["field"] == "通用名"
