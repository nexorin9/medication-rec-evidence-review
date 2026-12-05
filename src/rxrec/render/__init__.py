"""渲染层：设计令牌加载 + 终端排版骨架。

两个渲染面（终端摘要、XLSX 审查表）读同一份 ``design-system/tokens.json``，
口径不允许漂移。
"""

from rxrec.render.table import (
    Column,
    build_columns,
    render_header,
    render_row,
    render_separator,
    render_skeleton,
    render_status,
)
from rxrec.render.tokens import (
    SEMANTIC_NAMES,
    STATE_NAMES,
    colorize,
    load_tokens,
    marker,
    semantic_token,
    state_token,
    strip_ansi,
    token_path,
    xlsx_tokens,
)

__all__ = [
    "Column",
    "SEMANTIC_NAMES",
    "STATE_NAMES",
    "build_columns",
    "colorize",
    "load_tokens",
    "marker",
    "render_header",
    "render_row",
    "render_separator",
    "render_skeleton",
    "render_status",
    "semantic_token",
    "state_token",
    "strip_ansi",
    "token_path",
    "xlsx_tokens",
]
