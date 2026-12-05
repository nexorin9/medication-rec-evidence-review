"""终端渲染骨架：审查表摘要的表格排版与七态占位。

本模块只做**骨架**：把行列排版、七态占位、几何状态标记定死，
不接业务逻辑（不吃 Finding、不读文件）。真正的取数与判定在
``rxrec.rules`` / ``rxrec.findings``，接线路径在后续任务里补。

排版口径（与 XLSX 审查表同源）：

* 列宽取自令牌 ``xlsx.column_width``，终端与表格对同一列给同样的宽度；
* 中文按两倍宽计算（CJK 全角），表格才不会歪；
* 数值列右对齐，数字用等宽字体；
* 状态用几何字符 + 文字标签，不靠颜色单独表意（WCAG 1.4.1）。

七态占位：默认 / 禁用 / 加载 / 空 / 错 / 焦点 / 悬停说明。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Sequence

from rxrec.render.tokens import (
    SEMANTIC_NAMES,
    STATE_NAMES,
    colorize,
    colorize_state,
    marker,
    semantic_token,
    state_token,
    strip_ansi,
    xlsx_tokens,
)

#: 终端摘要展示的列（与审查表固定列序同名，宽度取同一份令牌）
TERMINAL_COLUMN_TITLES: tuple[str, ...] = (
    "序号",
    "药品",
    "剂量",
    "频次",
    "冲突类型",
    "严重度",
    "依据条款",
    "行号",
)

#: 右对齐的列（数字与行号）
RIGHT_ALIGNED: frozenset[str] = frozenset({"序号", "行号"})

#: 占位单元格用的字符（非业务数据）
PLACEHOLDER_CELL = "—"


@dataclass(frozen=True)
class Column:
    """一列：标题 + 显示宽度 + 对齐方式。"""

    title: str
    width: int
    align: str = "left"

    def pad(self, text: str) -> str:
        return pad_cell(text, self.width, self.align)


def display_width(text: str) -> int:
    """显示宽度：全角字符算两格。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def pad_cell(text: str, width: int, align: str = "left") -> str:
    """按显示宽度补齐单元格。"""
    gap = max(0, width - display_width(text))
    if align == "right":
        return " " * gap + text
    return text + " " * gap


def clip_cell(text: str, width: int) -> str:
    """超宽截断，尾部留省略号（保持宽度不变）。"""
    if display_width(text) <= width:
        return text
    out = ""
    used = 0
    for ch in text:
        step = display_width(ch)
        if used + step > max(0, width - 1):
            break
        out += ch
        used += step
    return out + "…"


def build_columns(titles: Sequence[str] = TERMINAL_COLUMN_TITLES) -> tuple[Column, ...]:
    """按令牌里的列宽造列定义。"""
    widths = xlsx_tokens().get("column_width", {})
    columns: list[Column] = []
    for title in titles:
        width = widths.get(title)
        columns.append(
            Column(
                title=title,
                width=int(width) if isinstance(width, (int, float)) else len(title) * 2,
                align="right" if title in RIGHT_ALIGNED else "left",
            )
        )
    return tuple(columns)


def render_header(columns: Sequence[Column]) -> str:
    """表头行。"""
    return " ".join(column.pad(column.title) for column in columns).rstrip()


def render_separator(columns: Sequence[Column]) -> str:
    """分隔线：用等宽字符，宽度与列一致。"""
    return " ".join("─" * column.width for column in columns).rstrip()


def render_row(
    values: Sequence[str],
    columns: Sequence[Column],
    *,
    semantic: str | None = None,
    enabled: bool | None = None,
) -> str:
    """一行数据；给了语义名就整行上语义色。"""
    cells: list[str] = []
    for index, column in enumerate(columns):
        raw = values[index] if index < len(values) else ""
        cells.append(column.pad(clip_cell(raw, column.width)))
    line = " ".join(cells).rstrip()
    if semantic:
        return colorize(line, semantic, enabled=enabled)
    return line


def render_status(semantic: str, *, enabled: bool | None = None) -> str:
    """状态前缀：几何标记 + 文字标签（不靠颜色单独表意）。"""
    token = semantic_token(semantic)
    glyph = str(token.get("marker", "")).strip() or marker(
        {"normal": "cleared", "hit": "hit", "undecidable": "undecidable", "unavailable": "unavailable", "error": "error"}[semantic]
    )
    label = str(token.get("label", "")).strip()
    body = f"{glyph} {label}".strip()
    return colorize(body, semantic, enabled=enabled)


def _placeholder_row(columns: Sequence[Column], text: str = PLACEHOLDER_CELL) -> str:
    return render_row([text] * len(columns), columns)


def render_skeleton(
    state: str,
    columns: Sequence[Column] | None = None,
    *,
    enabled: bool | None = None,
) -> str:
    """渲染某一态的骨架占位（不接业务逻辑）。

    七个态对应核查类产品的真实使用场景：数据脏、网络抖、用户点错。
    """
    if state not in STATE_NAMES:
        raise ValueError(f"没有 {state} 这一渲染态")
    cols = tuple(columns) if columns is not None else build_columns()
    head = render_header(cols)
    rule = render_separator(cols)

    if state == "default":
        return "\n".join([head, rule, _placeholder_row(cols)])
    if state == "disabled":
        return "\n".join([head, rule, colorize_state(_placeholder_row(cols), "disabled", enabled=enabled)])
    if state == "loading":
        progress = colorize_state(f"{marker('loading')} 正在解析材料…", "loading", enabled=enabled)
        return "\n".join([head, rule, progress])
    if state == "empty":
        tip = colorize_state("外院记录 0 条 —— 核对表只保留本院医嘱对照列", "empty", enabled=enabled)
        return "\n".join([head, rule, tip])
    if state == "error":
        tip = colorize_state("■ 哪个文件第几行解析失败 / 缺哪个环境变量", "error", enabled=enabled)
        return "\n".join([head, rule, tip])
    if state == "focus":
        focused = colorize_state(_placeholder_row(cols), "focus", enabled=enabled)
        return "\n".join([head, rule, focused])
    # hover：悬停说明行，解释列口径
    note = colorize_state("说明：依据条款列给出的是文号 + 条款，可回查原文", "hover", enabled=enabled)
    return "\n".join([head, rule, note])


def skeleton_states() -> tuple[str, ...]:
    """七态清单（渲染骨架与测试共用一份顺序）。"""
    return STATE_NAMES


def semantic_states() -> tuple[str, ...]:
    """语义色档位清单。"""
    return SEMANTIC_NAMES


__all__ = [
    "Column",
    "PLACEHOLDER_CELL",
    "RIGHT_ALIGNED",
    "TERMINAL_COLUMN_TITLES",
    "build_columns",
    "clip_cell",
    "display_width",
    "pad_cell",
    "render_header",
    "render_row",
    "render_separator",
    "render_skeleton",
    "render_status",
    "semantic_states",
    "skeleton_states",
    "state_token",
    "strip_ansi",
]
