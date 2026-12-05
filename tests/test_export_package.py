"""导出包：七件套落盘 + manifest 记录 + 脱敏自检 + 可复现性。

导出包是本产品唯一交付物——药师拿走它、内审拿它复现。所以这一组测试盯住
四件事：

1. **结构定死**：七件套齐全，审查表列序固定、Excel 双击不乱码；
2. **清单说得清**：输入指纹、依据版本、模型状态、每路取数结果都能核对；
3. **审计对得上**：一条判定一行审计，条数与 findings 一致；
4. **不带患者信息、且能复现**：脱敏自检命中即报错；同一输入跑两次
   除时间戳外逐字节一致。
"""

from __future__ import annotations

import csv
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from rxrec.adapters.base import SourceSummary
from rxrec.cli.main import run_assemble
from rxrec.engine.errors import RedactionError
from rxrec.export.audit import read_audit_jsonl
from rxrec.export.evidence_index import read_evidence_index
from rxrec.export.findings_jsonl import read_findings_jsonl
from rxrec.export.manifest import source_status
from rxrec.export.package import PACKAGE_FILES, package_dir_for, write_export_package
from rxrec.export.redact import scan_package
from rxrec.export.reproducible import file_digest, stable_digest
from rxrec.export.review_table import REVIEW_TABLE_COLUMNS, write_review_table_xlsx
from rxrec.findings.model import Finding
from rxrec.rules.table import RULESET_VERSION, ruleset_fingerprint

PROJECT_ROOT = Path(__file__).resolve().parents[1]
INBOX = PROJECT_ROOT / "tests" / "samples" / "inbox"
EXTERNAL_FILE = "外院处方_脱敏样例.xlsx"
LOCAL_FILE = "本院医嘱导出.csv"


@pytest.fixture()
def package(tmp_path: Path) -> Path:
    """跑一次批处理，返回导出包目录。"""
    summary = run_assemble(INBOX, tmp_path)
    return Path(summary["package_dir"])


# --------------------------------------------------------------------------
# 一、结构定死
# --------------------------------------------------------------------------


def test_package_contains_all_seven_parts(package: Path) -> None:
    """七件套齐全（外加原文留底目录）。"""
    for name in PACKAGE_FILES:
        assert (package / name).is_file(), f"导出包缺 {name}"
    assert (package / "origins").is_dir(), "导出包缺原文留底目录"


def test_review_table_csv_is_utf8_bom_with_fixed_columns(package: Path) -> None:
    raw = (package / "review_table.csv").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "审查表必须是 UTF-8 带 BOM，Excel 双击不乱码"
    table = list(csv.reader(raw.decode("utf-8-sig").splitlines()))
    assert tuple(table[0]) == REVIEW_TABLE_COLUMNS, "列序不能每批变"
    assert len(table) == 2, "样例批次只有一条命中"


def test_review_table_xlsx_has_frozen_header_filter_and_verdict_fill(package: Path) -> None:
    from openpyxl import load_workbook

    from rxrec.export.xlsx_style import fill_hex

    workbook = load_workbook(package / "review_table.xlsx")
    sheet = workbook.active
    assert sheet.freeze_panes == "A2", "首行必须冻结，药师往下翻时列名还在"
    assert sheet.auto_filter.ref, "必须开 autofilter，药师按严重度筛"
    assert sheet.max_column == len(REVIEW_TABLE_COLUMNS)
    assert sheet.cell(row=1, column=1).value == REVIEW_TABLE_COLUMNS[0]

    fill = sheet.cell(row=2, column=1).fill
    assert fill.fgColor.rgb == f"FF{fill_hex('flagged').lstrip('#').upper()}", "命中行要上 flagged 底色"
    workbook.close()


def test_review_table_xlsx_covers_three_verdict_fills(tmp_path: Path) -> None:
    """三档底色按判定态映射：命中 / 判不出 / 未命中各不相同。"""
    from openpyxl import load_workbook

    from rxrec.export.xlsx_style import fill_hex

    def make_finding(verdict: str) -> Finding:
        return Finding(
            issue_type="cross_org_duplicate",
            severity="high",
            basis_rule_id="C1",
            basis_file="domain/corpus/prescribing/rx_review_spec_full_医疗机构处方审核规范全文转载.html",
            basis_title="医疗机构处方审核规范",
            basis_doc="国卫办医发〔2018〕14号",
            basis_clause="第十五条（一）5",
            basis_excerpt="5.是否有重复给药和相互作用情况",
            drug_code="",
            drug_name="阿莫西林胶囊",
            generic_name="阿莫西林",
            source_org_codes=["EXT-037", "LOCAL"],
            verdict=verdict,
        )

    path = tmp_path / "三档.xlsx"
    write_review_table_xlsx(path, [make_finding("flagged"), make_finding("undecidable"), make_finding("cleared")])
    workbook = load_workbook(path)
    sheet = workbook.active
    colors = {sheet.cell(row=row, column=1).fill.fgColor.rgb for row in (2, 3, 4)}
    assert len(colors) == 3, "三档底色必须互不相同（判不出 ≠ 已通过）"
    assert f"FF{fill_hex('flagged').lstrip('#').upper()}" in colors
    assert f"FF{fill_hex('undecidable').lstrip('#').upper()}" in colors
    assert f"FF{fill_hex('cleared').lstrip('#').upper()}" in colors
    workbook.close()


def test_findings_jsonl_has_one_object_per_line(package: Path) -> None:
    raw = (package / "findings.jsonl").read_text(encoding="utf-8")
    lines = [line for line in raw.splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["finding_id"].startswith("F-")
    assert payload["verdict"] == "flagged"
    assert payload["review_status"] == "待确认"


def test_origins_are_byte_identical_copies_of_inputs(package: Path) -> None:
    """留底是原件的逐字节副本——改了字就等于改了证据。"""
    for name in (EXTERNAL_FILE, LOCAL_FILE):
        assert (package / "origins" / name).read_bytes() == (INBOX / name).read_bytes()

    index = json.loads((package / "origins" / "index.json").read_text(encoding="utf-8"))
    assert index["count"] == 2
    entry = index["origins"][LOCAL_FILE]
    assert entry["sha256"] == file_digest(INBOX / LOCAL_FILE)
    assert entry["origin_file"] == f"origins/{LOCAL_FILE}"


def test_evidence_index_maps_every_marker_back_to_a_source_line(package: Path) -> None:
    index = read_evidence_index(package / "evidence_index.json")
    assert index["count"] == 2
    markers = {entry["marker"] for entry in index["entries"]}
    assert f"{EXTERNAL_FILE}:6" in markers
    assert f"{LOCAL_FILE}:2" in markers
    for entry in index["entries"]:
        assert entry["source"] and entry["line_no"] > 0
        assert entry["field"] and entry["excerpt"]
        assert entry["line_sha256"], "每条证据都要有原文行指纹，留底被换过能看出来"
        assert entry["origin_file"].startswith("origins/")
        assert entry["finding_ids"], "每条证据都要指回它支撑的判定"


# --------------------------------------------------------------------------
# 二、清单说得清
# --------------------------------------------------------------------------


def test_manifest_records_input_fingerprints_ruleset_and_dict_version(package: Path) -> None:
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["package_version"]
    assert manifest["patient_ref"] == "PX-2026-0011"
    assert manifest["batch_ref"] == "B-20261118-01"

    inputs = {row["file"]: row for row in manifest["inputs"]}
    assert set(inputs) == {EXTERNAL_FILE, LOCAL_FILE}
    for name, row in inputs.items():
        assert row["sha256"] == file_digest(INBOX / name), "输入指纹要能现场重算"

    assert manifest["ruleset"]["version"] == RULESET_VERSION
    assert manifest["ruleset"]["fingerprint"] == ruleset_fingerprint()
    # task 5 扩展规则表后规则不止 C1：清单须登记全部已落盘规则，且含竖切的那条
    from rxrec.rules.table import RULES

    assert manifest["ruleset"]["rules"] == [rule.rule_id for rule in RULES]
    assert "C1" in manifest["ruleset"]["rules"]

    assert manifest["dictionaries"]["drug_dict_version"], "字典版本必须有一处交代"
    assert manifest["dictionaries"]["loaded"] is False
    assert manifest["dictionaries"]["note"]


def test_manifest_records_model_call_stats_and_degraded_flag(package: Path) -> None:
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    model = manifest["model"]
    for key in ("calls", "failures", "executed", "degraded", "endpoint_configured", "note"):
        assert key in model, f"模型统计缺 {key}"
    assert model["calls"] == 0
    assert model["failures"] == 0
    assert model["degraded"] is True, "没跑模型就必须标降级"
    assert "模型复核未执行" in model["note"]


def test_manifest_records_each_source_and_route_result(package: Path) -> None:
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    sources = {row["source"]: row for row in manifest["sources"]}
    assert sources[EXTERNAL_FILE]["status"] == "成功"
    assert sources[LOCAL_FILE]["status"] == "成功"
    assert sources[EXTERNAL_FILE]["parsed_rows"] == 6
    assert sources[EXTERNAL_FILE]["noise_rows"] == 4

    routes = {row["route"]: row for row in manifest["routes"]}
    assert routes["file_drop"]["status"] == "成功"
    assert routes["regional_http"]["status"] == "未取到"
    assert routes["his_view"]["status"] == "未取到"
    assert routes["regional_http"]["reason"], "没取到要说清为什么"


def test_source_status_three_states_are_distinct() -> None:
    base = SourceSummary(
        source="a.csv",
        source_org_code="EXT-037",
        source_org_name="外院",
        source_type="external_rx_file",
        physical_rows=3,
        parsed_rows=3,
    )
    assert source_status(base) == "成功"

    empty = SourceSummary(**{**base.__dict__, "parsed_rows": 0})
    assert source_status(empty) == "未取到", "通了但没数据 ≠ 成功"

    broken = SourceSummary(**{**base.__dict__, "usable": False})
    assert source_status(broken) == "不可用"


def test_manifest_artifacts_carry_stable_fingerprints(package: Path) -> None:
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    artifacts = {row["file"]: row for row in manifest["artifacts"]}
    assert "review_table.csv" in artifacts
    for name, row in artifacts.items():
        assert row["sha256"] == stable_digest(package / name), "清单里的指纹要能重算"


# --------------------------------------------------------------------------
# 三、审计对得上
# --------------------------------------------------------------------------


def test_audit_entries_align_with_findings(package: Path) -> None:
    findings = read_findings_jsonl(package / "findings.jsonl")
    audit = read_audit_jsonl(package / "audit.jsonl")
    assert len(audit) == len(findings), "有判定没留痕，或有留痕没判定"

    for entry, finding in zip(audit, findings):
        assert entry["finding_id"] == finding["finding_id"]
        assert entry["basis_rule_id"] == "C1"
        assert entry["basis_doc"] == "国卫办医发〔2018〕14号"
        assert entry["basis_clause"] == "第十五条（一）5"
        assert entry["evidence_refs"], "每条审计都要带证据行号"
        assert entry["evidence_refs"][0]["line_no"] > 0
        assert "model_call_id" in entry
        assert "reviewer" in entry
        assert entry["timestamp"], "每条审计都要有时间戳"
        assert entry["audit_id"].startswith("A-")


# --------------------------------------------------------------------------
# 四、脱敏自检
# --------------------------------------------------------------------------


def test_clean_sample_package_has_no_redaction_hit(package: Path) -> None:
    assert scan_package(package) == [], "脱敏样例不该命中任何患者可识别信息"


def test_redaction_hit_reports_file_and_line_and_blocks_the_package(tmp_path: Path) -> None:
    """材料里夹带手机号 → 报错并指出文件与行，且不留下导出包。"""
    inbox = tmp_path / "inbox"
    shutil.copytree(INBOX, inbox)
    target = inbox / LOCAL_FILE
    text = target.read_bytes().decode("gb18030")
    tampered = text.replace("执行中", "执行中 13800138000", 1)
    target.write_bytes(tampered.encode("gb18030"))

    out = tmp_path / "out"
    with pytest.raises(RedactionError) as excinfo:
        run_assemble(inbox, out)

    message = str(excinfo.value)
    assert "脱敏自检未通过" in message
    assert "13800138000" not in message, "命中的内容不回显（回显等于把患者信息抄进日志）"
    assert "本院医嘱导出.csv" in excinfo.value.hits
    assert "第 " in excinfo.value.hits and " 行" in excinfo.value.hits
    assert not (out / "PX-2026-0011-B-20261118-01").exists(), "命中的导出包不能留在磁盘上"


def test_package_only_carries_the_pseudo_patient_ref(package: Path) -> None:
    """导出包里出现的患者标识只有假名 patient_ref。"""
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["patient_ref"] == "PX-2026-0011", "只能用假名，不用真实住院号"

    index = read_evidence_index(package / "evidence_index.json")
    assert index["patient_ref"] == "PX-2026-0011"

    audit = read_audit_jsonl(package / "audit.jsonl")
    assert all("patient_ref" not in entry or entry["patient_ref"] == "PX-2026-0011" for entry in audit)


def test_redaction_patterns_cover_the_five_identifiers() -> None:
    from rxrec.export.redact import scan_text

    cases = {
        "姓名": "患者姓名：张三",
        "身份证号": "身份证号：110101199001011234",
        "住院号": "住院号：ZY20260001",
        "处方号": "处方号：CF20261118001",
        "手机号": "联系电话 13800138000",
    }
    for label, text in cases.items():
        hits = scan_text(text, "样例.txt")
        assert hits, f"「{label}」应被脱敏规则命中"
        assert any(label in hit.pattern_label for hit in hits), f"「{label}」命中规则名不对"


# --------------------------------------------------------------------------
# 五、可复现性
# --------------------------------------------------------------------------


def test_two_runs_produce_identical_package_except_timestamps(tmp_path: Path) -> None:
    """同一输入跑两次，除时间戳字段外逐字节一致。"""
    left = tmp_path / "left"
    right = tmp_path / "right"
    run_assemble(INBOX, left)
    run_assemble(INBOX, right)

    script = PROJECT_ROOT / "scripts" / "compare_packages.py"
    result = subprocess.run(
        [sys.executable, str(script), str(package_dir_for(left, "PX-2026-0011", "B-20261118-01")),
         str(package_dir_for(right, "PX-2026-0011", "B-20261118-01"))],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "逐字节一致" in result.stdout


def test_compare_script_detects_a_changed_artifact(tmp_path: Path) -> None:
    """比对脚本要真能抓出差异，不能永远报「一致」。"""
    left = tmp_path / "left"
    right = tmp_path / "right"
    run_assemble(INBOX, left)
    run_assemble(INBOX, right)

    left_pkg = package_dir_for(left, "PX-2026-0011", "B-20261118-01")
    right_pkg = package_dir_for(right, "PX-2026-0011", "B-20261118-01")
    (right_pkg / "review_table.csv").write_text("序号\r\n1\r\n", encoding="utf-8")

    script = PROJECT_ROOT / "scripts" / "compare_packages.py"
    result = subprocess.run(
        [sys.executable, str(script), str(left_pkg), str(right_pkg)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "review_table.csv" in result.stderr


def test_write_export_package_returns_written_parts(tmp_path: Path) -> None:
    """落盘器回执：件套、审计条数、脱敏命中数。"""
    from rxrec.adapters.file_drop import FileDropAdapter, InboxMeta
    from rxrec.rules.engine import evaluate_findings

    meta = InboxMeta.load(INBOX)
    batch = FileDropAdapter(INBOX, meta).fetch()
    findings = evaluate_findings(batch)

    package = tmp_path / "包"
    written = write_export_package(
        package_dir=package,
        inbox=INBOX,
        patient_ref="PX-2026-0011",
        batch_ref="B-20261118-01",
        findings=findings,
        batch=batch,
    )
    assert written["redaction_hits"] == 0
    assert written["audit_entries"] == len(findings)
    assert written["files"] == list(PACKAGE_FILES)
