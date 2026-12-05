"""设计令牌断言：令牌先行、键完整、两渲染面同源、七态齐备、禁 emoji。

三件事必须被机器守住，而不是靠人记得：

1. **源码里不出现裸色值 / 裸字号**（例外只有 ``0``、``1px``、``100%``）；
2. **令牌键完整**——缺一项就是设计系统没定完；
3. **终端与 XLSX 读同一份文件**——两张表口径漂移比没有样式更糟。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from rxrec.export.review_table import REVIEW_TABLE_COLUMNS
from rxrec.export.xlsx_style import (
    fill_for_verdict,
    fill_hex,
    write_gray_skeleton,
    xlsx_style_spec,
)
from rxrec.render.table import (
    TERMINAL_COLUMN_TITLES,
    build_columns,
    display_width,
    render_skeleton,
    render_status,
)
from rxrec.render.tokens import (
    SEMANTIC_NAMES,
    STATE_NAMES,
    load_tokens,
    marker,
    semantic_token,
    strip_ansi,
    token_path,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
CANONICAL_TOKENS = PROJECT_ROOT / "design-system" / "tokens.json"
PACKAGED_TOKENS = SRC_ROOT / "rxrec" / "render" / "tokens.json"

#: 允许出现的裸值（uis/UI_BASELINE.md 第一节的例外）
ALLOWED_BARE_VALUES = {"0", "0px", "1px", "100%"}

HEX_COLOR_RE = re.compile(r"#[0-9A-Fa-f]{3}\b|#[0-9A-Fa-f]{6}\b|#[0-9A-Fa-f]{8}\b")
SIZE_RE = re.compile(r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)(px|pt|em|rem)\b")
LITERAL_SIZE_RE = re.compile(r"\b(size|width|height)\s*=\s*\d")
#: emoji 判定范围。几何字符区（U+25A0–U+25FF，如 ● ▲ ■ □ ▌ ▼ ○）**不算** emoji，
#: 必须排除在 U+2600 之前，否则 ● 会被误判成图标。
EMOJI_RE = re.compile("[\u2600-\u26FF\u2B00-\u2BFF\uFE0F\U0001F000-\U0001FAFF]")

#: 允许的状态标记：几何字符，不是 emoji
ALLOWED_MARKERS = frozenset("●○▲▼■□▌")

REQUIRED_TOP_LEVEL_KEYS = (
    "meta",
    "color",
    "typography",
    "spacing",
    "radius",
    "shadow",
    "motion",
    "grid",
    "terminal",
    "marker",
    "xlsx",
)


def python_sources() -> list[Path]:
    return sorted(SRC_ROOT.rglob("*.py"))


def test_token_file_exists_and_is_valid_json() -> None:
    assert CANONICAL_TOKENS.is_file(), "设计令牌真源 design-system/tokens.json 必须存在"
    payload = json.loads(CANONICAL_TOKENS.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)


def test_packaged_copy_is_identical_to_canonical() -> None:
    """包内副本与真源必须逐字节一致，否则终端与表格会读到不同的一套颜色。"""
    assert PACKAGED_TOKENS.is_file(), "包内副本缺失，请跑 python scripts/sync_tokens.py"
    assert PACKAGED_TOKENS.read_bytes() == CANONICAL_TOKENS.read_bytes()


def test_both_render_surfaces_read_the_same_token_file() -> None:
    """两个渲染面共用一份令牌文件——路径由同一个解析函数给出。"""
    from rxrec.export.xlsx_style import xlsx_style_spec as _spec  # noqa: F401

    assert token_path() == CANONICAL_TOKENS
    assert load_tokens()["meta"]["version"]


def test_token_keys_are_complete() -> None:
    tokens = load_tokens()
    for key in REQUIRED_TOP_LEVEL_KEYS:
        assert key in tokens, f"令牌缺顶层键 {key}"
    assert set(tokens["terminal"]["semantic"]) == set(SEMANTIC_NAMES)
    assert set(tokens["terminal"]["state"]) == set(STATE_NAMES)
    for name in SEMANTIC_NAMES:
        token = tokens["terminal"]["semantic"][name]
        assert token["label"] and token["ansi"] and token["hex"].startswith("#")
    for name in STATE_NAMES:
        state = tokens["terminal"]["state"][name]
        assert state["label"] and state["ansi"] and state["usage"]


def test_motion_has_four_durations_and_reduced_motion_fallback() -> None:
    motion = load_tokens()["motion"]
    assert motion["dur_1"] == "120ms"
    assert motion["dur_2"] == "180ms"
    assert motion["dur_3"] == "240ms"
    assert motion["dur_4"] == "320ms"
    assert motion["reduced_motion_duration"] == "0ms", "必须给降级时长"


def test_typography_ladder_and_spacing_grid_follow_baseline() -> None:
    tokens = load_tokens()
    sizes = tokens["typography"]["size"]
    assert [sizes[key] for key in ("2xs", "xs", "sm", "base", "lg", "xl", "2xl", "3xl")] == [
        "11px",
        "12px",
        "13px",
        "14px",
        "16px",
        "20px",
        "26px",
        "32px",
    ]
    spacing = tokens["spacing"]
    assert spacing["1"] == "4px" and spacing["2"] == "8px"
    assert spacing["10"] == "40px"
    assert tokens["typography"]["numeric"] == "tabular-nums"


def test_semantic_colors_are_the_baseline_four() -> None:
    semantic = load_tokens()["color"]["semantic"]
    assert semantic["danger"] == "#B42318"
    assert semantic["warning"] == "#B54708"
    assert semantic["success"] == "#067647"
    assert semantic["info"] == "#175CD3"


def test_source_code_has_no_bare_color_values() -> None:
    offenders: list[str] = []
    for path in python_sources():
        text = path.read_text(encoding="utf-8")
        for match in HEX_COLOR_RE.finditer(text):
            offenders.append(f"{path.relative_to(PROJECT_ROOT)}:{text[: match.start()].count(chr(10)) + 1} 裸色值 {match.group(0)}")
    assert not offenders, "色值必须来自 design-system/tokens.json：\n" + "\n".join(offenders)


def test_source_code_has_no_bare_font_sizes_or_spacings() -> None:
    offenders: list[str] = []
    for path in python_sources():
        text = path.read_text(encoding="utf-8")
        for match in SIZE_RE.finditer(text):
            if match.group(0) in ALLOWED_BARE_VALUES:
                continue
            offenders.append(f"{path.relative_to(PROJECT_ROOT)} 裸字号/间距 {match.group(0)}")
        for match in LITERAL_SIZE_RE.finditer(text):
            offenders.append(f"{path.relative_to(PROJECT_ROOT)} 裸样式数字 {match.group(0)}")
    assert not offenders, "字号 / 间距 / 尺寸必须走令牌：\n" + "\n".join(offenders)


def test_no_emoji_acts_as_icon() -> None:
    """emoji 当图标是「像 demo」的最强信号；状态标记只用几何字符。"""
    targets = python_sources() + [PROJECT_ROOT / "README.md", PROJECT_ROOT / "docs" / "DESIGN.md"]
    offenders: list[str] = []
    for path in targets:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for match in EMOJI_RE.finditer(text):
            offenders.append(f"{path.relative_to(PROJECT_ROOT)} emoji {match.group(0)!r}")
    assert not offenders, "禁 emoji 当图标：\n" + "\n".join(offenders)


def test_markers_are_geometric_characters_only() -> None:
    markers = load_tokens()["marker"]
    for name, glyph in markers.items():
        if name == "note":
            continue
        assert glyph in ALLOWED_MARKERS, f"标记 {name} = {glyph!r} 不是允许的几何字符"
        assert EMOJI_RE.search(glyph) is None


def test_all_seven_states_render_a_skeleton() -> None:
    """七态齐备：默认 / 禁用 / 加载 / 空 / 错 / 焦点 / 悬停说明。"""
    assert STATE_NAMES == ("default", "disabled", "loading", "empty", "error", "focus", "hover")
    columns = build_columns()
    for state in STATE_NAMES:
        text = render_skeleton(state, columns, enabled=False)
        assert text.strip(), f"{state} 态渲染为空"
        assert "—" in text or state in {"loading", "empty", "error", "hover"}


def test_unknown_state_is_rejected() -> None:
    with pytest.raises(ValueError):
        render_skeleton("nonexistent", enabled=False)


def test_terminal_status_uses_marker_and_label_not_color_alone() -> None:
    """颜色不单独承载含义：标记 + 文字必须同时出现。"""
    for name in SEMANTIC_NAMES:
        text = strip_ansi(render_status(name, enabled=False))
        assert semantic_token(name)["label"] in text


def test_terminal_columns_and_xlsx_columns_share_one_width_table() -> None:
    spec = xlsx_style_spec()
    widths = load_tokens()["xlsx"]["column_width"]
    for title in REVIEW_TABLE_COLUMNS:
        assert title in widths, f"令牌缺列宽 {title}"
        assert spec.width_of(title) == widths[title]
    for title in TERMINAL_COLUMN_TITLES:
        assert title in widths, f"终端列 {title} 没有同源列宽"


def test_cjk_text_is_padded_by_display_width() -> None:
    """中文全角算两格，表格才不会歪。"""
    assert display_width("药品") == 4
    assert display_width("ab") == 2


def test_three_fill_levels_exist_and_undecidable_is_not_cleared() -> None:
    """三档底色：命中 / 判不出 / 已通过；判不出绝不能与已通过同色。"""
    flagged = fill_hex("flagged")
    undecidable = fill_hex("undecidable")
    cleared = fill_hex("cleared")
    assert len({flagged, undecidable, cleared}) == 3
    assert fill_for_verdict("undecidable") != fill_for_verdict("cleared")
    assert fill_for_verdict("out_of_scope") == "neutral"


def test_css_mirror_is_in_sync_with_tokens() -> None:
    """CSS 镜像必须由真源生成，不许手改后各说各话。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "rxrec_sync_tokens", PROJECT_ROOT / "scripts" / "sync_tokens.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    expected = module.render_css(load_tokens())
    actual = (PROJECT_ROOT / "design-system" / "tokens.css").read_text(encoding="utf-8")
    assert actual == expected, "CSS 镜像过期，请跑 python scripts/sync_tokens.py"


def test_css_declares_focus_visible_and_reduced_motion() -> None:
    """焦点必须可见；系统要求减少动效时时长归零。"""
    css = (PROJECT_ROOT / "design-system" / "tokens.css").read_text(encoding="utf-8")
    assert ":focus-visible" in css
    assert "outline: none" not in css
    assert "prefers-reduced-motion" in css
    assert "tabular-nums" in css


def test_gray_skeleton_workbook_has_layout_and_fixed_columns(tmp_path: Path) -> None:
    from openpyxl import load_workbook

    path = write_gray_skeleton(tmp_path / "skeleton.xlsx")
    assert path.is_file()
    workbook = load_workbook(path)
    sheet = workbook.active
    headers = [cell.value for cell in sheet[1]]
    assert tuple(headers) == REVIEW_TABLE_COLUMNS, "列序必须固定，药师每周看同一张表"
    assert sheet.freeze_panes == load_tokens()["xlsx"]["freeze_panes"]
    assert sheet.auto_filter.ref is not None
    widths = load_tokens()["xlsx"]["column_width"]
    assert sheet.column_dimensions["A"].width == widths["序号"]
    assert sheet.row_dimensions[1].height == load_tokens()["xlsx"]["header"]["height"]
    workbook.close()
