#!/usr/bin/env python3
"""把设计令牌同步到包内副本与 CSS 镜像。

``design-system/tokens.json`` 是人改的真源；本脚本从它派生两份产物：

* ``src/rxrec/render/tokens.json`` —— 给非 editable 安装用的包内副本；
* ``design-system/tokens.css`` —— 给未来任何 Web 渲染面用的 CSS 变量镜像
  （含 ``:focus-visible`` 与 ``prefers-reduced-motion`` 降级块）。

两份产物都必须与真源一致——不一致时 ``tests/test_tokens.py`` 会直接失败，
防止终端与表格读到不同的一套颜色，也防止 CSS 与令牌各说各话。

用法::

    python scripts/sync_tokens.py          # 写入两份产物
    python scripts/sync_tokens.py --check  # 只检查不写入，不一致即非零退出
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CANONICAL = PROJECT_ROOT / "design-system" / "tokens.json"
PACKAGED = PROJECT_ROOT / "src" / "rxrec" / "render" / "tokens.json"
CSS_MIRROR = PROJECT_ROOT / "design-system" / "tokens.css"

#: rem 换算基数（16px = 1rem）
REM_BASE = 16

_BRAND_NAMES = {
    "primary": "primary",
    "primary_dark": "primary-dark",
    "primary_light": "primary-light",
    "on_primary": "on-primary",
}
_SEMANTIC_NAMES = {
    "danger": "danger",
    "warning": "warning",
    "success": "success",
    "info": "info",
    "on_semantic": "on-semantic",
}
_NEUTRAL_NAMES = {
    "page": "page",
    "surface": "surface",
    "border": "border",
    "text": "text",
    "text_muted": "text-muted",
    "text_placeholder": "text-placeholder",
    "disabled_bg": "disabled-bg",
}


def px_to_rem(value: str) -> str:
    """``14px`` → ``0.875rem``；非 px 值原样返回。"""
    if not isinstance(value, str) or not value.endswith("px"):
        return value
    number = float(value[:-2])
    text = f"{number / REM_BASE:.4f}".rstrip("0").rstrip(".")
    return f"{text}rem"


def render_css(tokens: dict[str, Any]) -> str:
    """从令牌表渲染 CSS 变量镜像。"""
    color = tokens.get("color", {})
    typography = tokens.get("typography", {})
    motion = tokens.get("motion", {})
    grid = tokens.get("grid", {})

    lines: list[str] = []
    lines.append("/* 自动生成，请勿手改：python scripts/sync_tokens.py */")
    lines.append("/* 真源：design-system/tokens.json —— 终端与 XLSX 审查表读的是同一份令牌 */")
    lines.append("")
    lines.append(":root {")

    for key, name in _BRAND_NAMES.items():
        value = color.get("brand", {}).get(key)
        if isinstance(value, str):
            lines.append(f"  --color-{name}: {value};")
    for key, name in _SEMANTIC_NAMES.items():
        value = color.get("semantic", {}).get(key)
        if isinstance(value, str):
            lines.append(f"  --color-{name}: {value};")
    for key, name in _NEUTRAL_NAMES.items():
        value = color.get("neutral", {}).get(key)
        if isinstance(value, str):
            lines.append(f"  --color-{name}: {value};")

    for key, value in typography.get("size", {}).items():
        lines.append(f"  --text-{key}: {px_to_rem(value)};")
    for key, value in typography.get("weight", {}).items():
        lines.append(f"  --weight-{key}: {value};")
    for key, value in typography.get("line_height", {}).items():
        lines.append(f"  --line-height-{key}: {value};")
    font_sans = typography.get("font_sans")
    if isinstance(font_sans, str):
        lines.append(f"  --font-sans: {font_sans};")
    font_mono = typography.get("font_mono")
    if isinstance(font_mono, str):
        lines.append(f"  --font-mono: {font_mono};")
    lines.append(f"  --font-numeric: {typography.get('numeric', 'tabular-nums')};")

    for key, value in tokens.get("spacing", {}).items():
        lines.append(f"  --space-{key}: {px_to_rem(value)};")
    for key, value in tokens.get("radius", {}).items():
        lines.append(f"  --radius-{key}: {value};")
    for key, value in tokens.get("shadow", {}).items():
        lines.append(f"  --shadow-{key}: {value};")
    for key in ("dur_1", "dur_2", "dur_3", "dur_4"):
        value = motion.get(key)
        if isinstance(value, str):
            lines.append(f"  --{key.replace('_', '-')}: {value};")
    for key, name in (("ease_enter", "ease-enter"), ("ease_exit", "ease-exit"), ("ease_move", "ease-move")):
        value = motion.get(key)
        if isinstance(value, str):
            lines.append(f"  --{name}: {value};")
    for key, value in grid.items():
        name = key[len("table_"):] if key.startswith("table_") else key
        lines.append(f"  --table-{name.replace('_', '-')}: {px_to_rem(value)};")

    lines.append("  --ring: var(--color-primary);")
    lines.append("}")
    lines.append("")
    lines.append("/* 焦点必须可见：禁止用 outline:none 了事（uis/UI_BASELINE.md 第五节） */")
    lines.append(":focus-visible {")
    lines.append("  outline: 2px solid var(--ring);")
    lines.append("  outline-offset: 2px;")
    lines.append("}")
    lines.append("")
    lines.append("/* 数值列等宽对齐，否则数字会跳字 */")
    lines.append(".numeric, table td.numeric, table th.numeric {")
    lines.append("  font-variant-numeric: tabular-nums;")
    lines.append("}")
    lines.append("")
    lines.append("/* 降级：系统要求减少动效时，时长归零 */")
    lines.append("@media (prefers-reduced-motion: reduce) {")
    lines.append("  :root {")
    for key in ("dur_1", "dur_2", "dur_3", "dur_4"):
        lines.append(f"    --{key.replace('_', '-')}: {motion.get('reduced_motion_duration', '0ms')};")
    lines.append("  }")
    lines.append("}")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="同步设计令牌到包内副本与 CSS 镜像")
    parser.add_argument("--check", action="store_true", help="只检查一致性，不写入")
    args = parser.parse_args(argv)

    if not CANONICAL.is_file():
        print(f"找不到令牌真源：{CANONICAL}", file=sys.stderr)
        return 2

    tokens = json.loads(CANONICAL.read_text(encoding="utf-8"))
    css = render_css(tokens)

    if args.check:
        problems: list[str] = []
        if not PACKAGED.is_file():
            problems.append(f"包内副本不存在：{PACKAGED}")
        elif PACKAGED.read_bytes() != CANONICAL.read_bytes():
            problems.append("包内副本与 design-system/tokens.json 不一致")
        if not CSS_MIRROR.is_file():
            problems.append(f"CSS 镜像不存在：{CSS_MIRROR}")
        elif CSS_MIRROR.read_text(encoding="utf-8") != css:
            problems.append("CSS 镜像与 design-system/tokens.json 不一致")
        if problems:
            print("；".join(problems), file=sys.stderr)
            print("请跑 python scripts/sync_tokens.py", file=sys.stderr)
            return 1
        print("令牌、包内副本与 CSS 镜像三者一致")
        return 0

    PACKAGED.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(CANONICAL, PACKAGED)
    CSS_MIRROR.write_text(css, encoding="utf-8")
    print(f"已同步：{CANONICAL} → {PACKAGED} / {CSS_MIRROR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
