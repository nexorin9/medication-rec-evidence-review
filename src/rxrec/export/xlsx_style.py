"""XLSX 审查表样式令牌与渲染骨架。

样式全部取自 ``design-system/tokens.json``（与终端渲染面读**同一份**）：
三档底色、表头样式、列宽、冻结首行、行高、字号一律走令牌，
代码里不写裸色值与裸字号。

本模块提供两样东西：

* :func:`xlsx_style_spec` —— 样式规格（从令牌读出的结构化数据）；
* :func:`write_gray_skeleton` —— 灰度骨架工作簿，**只出占位不接业务逻辑**：
  固定列序的表头 + 一行占位行 + 冻结首行 + autofilter + 列宽。

真实底色映射（三档底色按判定态）在 :func:`fill_for_verdict`；
审查表版式定稿由后续任务接上，本任务只把容器与口径备好。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from rxrec.export.review_table import REVIEW_TABLE_COLUMNS
from rxrec.render.tokens import xlsx_tokens


def _argb(hex_value: str) -> str:
    """把 ``#RRGGBB`` 转成 openpyxl 认的 ``AARRGGBB``（alpha 取自令牌）。"""
    alpha = str(xlsx_tokens().get("alpha_prefix", "FF"))
    return f"{alpha}{hex_value.lstrip('#').upper()}"


def _require_int(section: dict[str, Any], key: str, path: str) -> int:
    """令牌里缺项即报错——不许用裸默认值兜底（令牌先行）。"""
    value = section.get(key)
    if not isinstance(value, (int, float)):
        raise KeyError(f"令牌缺项 {path}.{key}")
    return int(value)


@dataclass(frozen=True)
class ColumnSpec:
    """一列的展示规格。"""

    title: str
    width: int
    align: str = "left"


@dataclass(frozen=True)
class XlsxStyleSpec:
    """一张审查表的样式规格（全部来自令牌）。"""

    columns: tuple[ColumnSpec, ...]
    header_fill: str
    header_font_color: str
    header_bold: bool
    header_align: str
    header_height: int
    fills: dict[str, str]
    body_font_name: str
    body_font_color: str
    muted_font_color: str
    body_size: int
    header_size: int
    note_size: int
    row_height: int
    note_height: int
    freeze_panes: str
    autofilter: bool
    text_align: str
    number_align: str
    alpha_prefix: str

    @property
    def titles(self) -> tuple[str, ...]:
        return tuple(column.title for column in self.columns)

    def width_of(self, title: str) -> int:
        for column in self.columns:
            if column.title == title:
                return column.width
        return 0


def xlsx_style_spec() -> XlsxStyleSpec:
    """从令牌读出样式规格。"""
    tokens = xlsx_tokens()
    header = tokens.get("header", {})
    font = tokens.get("font", {})
    fill = tokens.get("fill", {})
    heights = tokens.get("row_height", {})
    align = tokens.get("align", {})
    widths = tokens.get("column_width", {})
    columns = tuple(
        ColumnSpec(
            title=title,
            width=_require_int(widths, title, "xlsx.column_width"),
            align=align.get("number", "left") if title in ("序号", "行号") else align.get("text", "left"),
        )
        for title in REVIEW_TABLE_COLUMNS
    )
    return XlsxStyleSpec(
        columns=columns,
        header_fill=str(header.get("fill", "")),
        header_font_color=str(header.get("font_color", "")),
        header_bold=bool(header.get("bold", True)),
        header_align=str(header.get("align", "center")),
        header_height=_require_int(header, "height", "xlsx.header.height"),
        fills={str(key): str(value) for key, value in fill.items() if isinstance(value, str)},
        body_font_name=str(font.get("body_name", "")),
        body_font_color=str(font.get("body_color", "")),
        muted_font_color=str(font.get("muted_color", "")),
        body_size=int(font.get("body_size", 10)),
        header_size=int(font.get("header_size", 11)),
        note_size=int(font.get("note_size", 9)),
        row_height=int(heights.get("body", 22)),
        note_height=int(heights.get("note", 18)),
        freeze_panes=str(tokens.get("freeze_panes", "A2")),
        autofilter=bool(tokens.get("autofilter", True)),
        text_align=str(align.get("text", "left")),
        number_align=str(align.get("number", "right")),
        alpha_prefix=str(tokens.get("alpha_prefix", "FF")),
    )


def fill_for_verdict(verdict: str) -> str:
    """判定态 → 底色档位。

    三档底色：flagged（命中待处理）/ undecidable（判不出待人工判断）/
    cleared（复核无问题）。判不出绝不会被当成 cleared。
    """
    mapping = xlsx_tokens().get("verdict_fill", {})
    fill_name = mapping.get(verdict)
    if not isinstance(fill_name, str):
        raise KeyError(f"判定态 {verdict} 没有对应的底色档位")
    return fill_name


def fill_hex(verdict: str) -> str:
    """判定态 → 底色色值（十六进制，含 #）。"""
    spec = xlsx_style_spec()
    fill_name = fill_for_verdict(verdict)
    if fill_name not in spec.fills:
        raise KeyError(f"底色档位 {fill_name} 在令牌里没有色值")
    return spec.fills[fill_name]


def style_for_cell(
    cell: Any,
    spec: XlsxStyleSpec,
    *,
    header: bool = False,
    verdict: str | None = None,
    align: str | None = None,
) -> None:
    """给一个单元格套样式（表头或按判定态上底色）。"""
    from openpyxl.styles import Alignment, Font, PatternFill

    if header:
        cell.fill = PatternFill("solid", fgColor=_argb(spec.header_fill))
        cell.font = Font(
            name=spec.body_font_name,
            size=spec.header_size,
            bold=spec.header_bold,
            color=_argb(spec.header_font_color),
        )
        cell.alignment = Alignment(horizontal=spec.header_align, vertical="center")
        return

    if verdict:
        cell.fill = PatternFill("solid", fgColor=_argb(fill_hex(verdict)))
    cell.font = Font(name=spec.body_font_name, size=spec.body_size, color=_argb(spec.body_font_color))
    cell.alignment = Alignment(horizontal=align or spec.text_align, vertical="center", wrap_text=False)


def apply_sheet_layout(sheet: Any, spec: XlsxStyleSpec) -> None:
    """把版式（冻结首行 + autofilter + 列宽 + 行高）落到工作表上。"""
    for index, column in enumerate(spec.columns, start=1):
        letter = sheet.cell(row=1, column=index).column_letter
        sheet.column_dimensions[letter].width = column.width
    sheet.row_dimensions[1].height = spec.header_height
    if spec.freeze_panes:
        sheet.freeze_panes = spec.freeze_panes
    if spec.autofilter:
        sheet.auto_filter.ref = f"A1:{sheet.cell(row=1, column=len(spec.columns)).column_letter}1"


def write_gray_skeleton(path: Path, columns: Sequence[str] | None = None) -> Path:
    """写一份灰度骨架工作簿（只出占位，不接业务逻辑）。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    spec = xlsx_style_spec()
    skeleton = xlsx_tokens().get("skeleton", {})
    titles = tuple(columns) if columns else REVIEW_TABLE_COLUMNS

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "审查表骨架"

    for index, title in enumerate(titles, start=1):
        cell = sheet.cell(row=1, column=index, value=title)
        cell.fill = PatternFill("solid", fgColor=_argb(str(skeleton.get("header_fill", ""))))
        cell.font = Font(
            name=spec.body_font_name,
            size=spec.header_size,
            bold=True,
            color=_argb(str(skeleton.get("header_font", ""))),
        )
        cell.alignment = Alignment(horizontal=spec.header_align, vertical="center")

    for index in range(1, len(titles) + 1):
        cell = sheet.cell(row=2, column=index, value="—")
        cell.fill = PatternFill("solid", fgColor=_argb(str(skeleton.get("cell_fill", ""))))
        cell.font = Font(name=spec.body_font_name, size=spec.body_size, color=_argb(str(skeleton.get("cell_font", ""))))

    sheet.row_dimensions[1].height = spec.header_height
    sheet.row_dimensions[2].height = spec.row_height
    for index, title in enumerate(titles, start=1):
        letter = sheet.cell(row=1, column=index).column_letter
        sheet.column_dimensions[letter].width = _require_int(
            {title: spec.width_of(title) for title in titles}, title, "xlsx.column_width"
        )
    if spec.freeze_panes:
        sheet.freeze_panes = spec.freeze_panes
    if spec.autofilter:
        sheet.auto_filter.ref = f"A1:{sheet.cell(row=1, column=len(titles)).column_letter}1"

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    workbook.close()
    return path


__all__ = [
    "ColumnSpec",
    "XlsxStyleSpec",
    "apply_sheet_layout",
    "fill_for_verdict",
    "fill_hex",
    "style_for_cell",
    "write_gray_skeleton",
    "xlsx_style_spec",
]
