"""审查表导出：固定列序 + UTF-8 带 BOM，药师在 Excel 里逐条勾选复核状态。

列序固定不变（药师每周都要看同一张表，列序不能每批变）：

    序号 / 药品 / 规格 / 剂量 / 频次 / 疗程 / 来源 / 行号 / 冲突类型 / 严重度 /
    依据条款 / 证据摘录 / 复核状态 / 复核人 / 备注

CSV 用 UTF-8 带 BOM 落盘——Excel 双击打开不乱码，药师不用先转码。
"""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from typing import Any

from rxrec.findings.model import Finding

#: 工作簿属性的固定时刻（保证同一输入两次跑批的 xlsx 字节一致）
FIXED_WORKBOOK_TIME = datetime(2000, 1, 1, 0, 0, 0)

REVIEW_TABLE_COLUMNS: tuple[str, ...] = (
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

_EXCERPT_CELL_MAX = 60


def build_row(finding: Finding, index: int) -> dict[str, str]:
    """把一条 finding 摊成审查表的一行。"""
    excerpt = finding.evidence_refs[0].excerpt if finding.evidence_refs else ""
    if len(excerpt) > _EXCERPT_CELL_MAX:
        excerpt = excerpt[:_EXCERPT_CELL_MAX] + "…"
    locators = "；".join(ref.locator for ref in finding.evidence_refs)
    return {
        "序号": str(index),
        "药品": " ／ ".join(finding.drug_names) if finding.drug_names else finding.drug_name,
        "规格": finding.spec,
        "剂量": finding.dose,
        "频次": finding.freq,
        "疗程": finding.days,
        "来源": " + ".join(finding.source_org_codes),
        "行号": locators,
        "冲突类型": finding.issue_type,
        "严重度": finding.severity,
        "依据条款": finding.basis_text,
        "证据摘录": excerpt,
        "复核状态": finding.review_status,
        "复核人": finding.reviewer,
        "备注": finding.suggestion_draft,
    }


def write_review_table_csv(path: Path, findings: list[Finding]) -> Path:
    """写审查表 CSV（UTF-8 带 BOM、固定列序）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(REVIEW_TABLE_COLUMNS), extrasaction="ignore")
        writer.writeheader()
        for index, finding in enumerate(findings, start=1):
            writer.writerow(build_row(finding, index))
    return path


def write_review_table_xlsx(path: Path, findings: list[Finding]) -> Path:
    """写审查表 XLSX（冻结首行 + autofilter + 三档底色）。

    版式全部走 ``xlsx_style`` 的令牌：表头样式、三档底色、列宽、冻结首行。
    写完把 zip 条目时刻改写成固定值——否则两次跑批的字节不一致，
    导出包就没法「同一输入跑两次逐字节复现」。
    """
    from openpyxl import Workbook

    from rxrec.export.reproducible import normalize_zip_timestamps
    from rxrec.export.xlsx_style import apply_sheet_layout, style_for_cell, xlsx_style_spec

    spec = xlsx_style_spec()
    workbook = Workbook()
    # 工作簿属性里的创建/修改时刻也固定住：openpyxl 默认写当前时间，
    # 那样两次跑批的 xlsx 字节就不一样了。真实产出时间记在 manifest.json 的 created_at。
    workbook.properties.created = FIXED_WORKBOOK_TIME
    workbook.properties.modified = FIXED_WORKBOOK_TIME
    sheet = workbook.active
    sheet.title = "跨机构用药重整审查表"

    for column_no, title in enumerate(REVIEW_TABLE_COLUMNS, start=1):
        cell = sheet.cell(row=1, column=column_no, value=title)
        style_for_cell(cell, spec, header=True)

    numeric_columns = {"序号", "行号"}
    for row_no, finding in enumerate(findings, start=2):
        row = build_row(finding, row_no - 1)
        for column_no, title in enumerate(REVIEW_TABLE_COLUMNS, start=1):
            cell = sheet.cell(row=row_no, column=column_no, value=row[title])
            style_for_cell(
                cell,
                spec,
                verdict=finding.verdict,
                align=spec.number_align if title in numeric_columns else spec.text_align,
            )
        sheet.row_dimensions[row_no].height = spec.row_height

    apply_sheet_layout(sheet, spec)
    apply_review_status_validation(sheet, spec, last_row=max(2, len(findings) + 1))

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    workbook.close()
    normalize_zip_timestamps(path)
    return path


def apply_review_status_validation(sheet: Any, spec: Any, *, last_row: int) -> None:
    """给「复核状态」列挂下拉选项（药师勾选体验，task 44）。

    下拉取值域与写回字段规范同源（``sheet_states.REVIEW_STATUS_OPTIONS``），
    避免表格里能选、写回时却报「取值非法」。校验对象的范围从表头下一行到末行；
    findings 为空时仍覆盖一行，方便药师提前看到可选项。
    """
    from openpyxl.worksheet.datavalidation import DataValidation

    from rxrec.export.sheet_states import REVIEW_STATUS_OPTIONS

    column_no = REVIEW_TABLE_COLUMNS.index("复核状态") + 1
    letter = sheet.cell(row=1, column=column_no).column_letter
    options = ",".join(REVIEW_STATUS_OPTIONS)
    validation = DataValidation(type="list", formula1=f'"{options}"', allow_blank=True)
    validation.error = "复核状态只能选：已确认 / 需修改 / 不适用"
    validation.errorTitle = "取值不在下拉域内"
    validation.prompt = "请选择复核状态；未勾选的条目不会提交"
    validation.promptTitle = "药师复核"
    validation.showErrorMessage = True
    validation.showInputMessage = True
    sheet.add_data_validation(validation)
    validation.add(f"{letter}2:{letter}{last_row}")


__all__ = [
    "FIXED_WORKBOOK_TIME",
    "REVIEW_TABLE_COLUMNS",
    "apply_review_status_validation",
    "build_row",
    "write_review_table_csv",
    "write_review_table_xlsx",
]
