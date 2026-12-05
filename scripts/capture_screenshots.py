#!/usr/bin/env python3
"""采集真实运行截图到 docs/screenshots/（task 14）。

截图必须是真实运行产物，不用概念图或设计稿冒充。本产品是「批处理 CLI + XLSX
审查表」交付形态、无浏览器界面，因此截图分两类：

1. **终端会话**：真的跑 ``rxrec`` 命令，把 stdout/stderr 原样捕获，用等宽字体
   渲染成 PNG——渲染的是程序真实输出的一个字节都没改的文本；
2. **XLSX 首屏**：用 openpyxl 读真实生成的 review_table.xlsx 的单元格值与底色，
   按列宽/行高画成 PNG——渲染的是导出包的真实内容。

渲染只是「把真实输出画成图片以便审阅」，不修饰、不补字、不改色。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SHOTS = PROJECT_ROOT / "docs" / "screenshots"
FONT_CANDIDATES = (
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/SFNSMono.ttf",
    "/System/Library/Fonts/Courier.ttc",
)
FONT_SIZE = 15
LINE_H = 22
PAD_X = 18
PAD_Y = 16
BG = (247, 248, 248)
FG = (26, 31, 36)
MUTED = (91, 102, 112)


def _font(size: int = FONT_SIZE) -> ImageFont.FreeTypeFont:
    for candidate in FONT_CANDIDATES:
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def render_terminal(text: str, name: str, *, title: str = "") -> Path:
    """把真实终端输出渲染成 PNG（文本逐字取自捕获的 stdout/stderr）。"""
    lines = text.rstrip("\n").splitlines() or [""]
    if title:
        lines = [f"$ {title}", ""] + lines
    font = _font()
    width = max(len(line) for line in lines) * 9 + PAD_X * 2
    width = max(560, min(width, 1400))
    height = len(lines) * LINE_H + PAD_Y * 2
    image = Image.new("RGB", (width, height), BG)
    draw = ImageDraw.Draw(image)
    for index, line in enumerate(lines):
        draw.text((PAD_X, PAD_Y + index * LINE_H), line, font=font, fill=FG)
    SHOTS.mkdir(parents=True, exist_ok=True)
    path = SHOTS / name
    image.save(path)
    return path


def run_cli(args: list[str], *, env: dict[str, str] | None = None) -> str:
    """真的跑一次 CLI，返回合并的 stdout/stderr（一字不改）。"""
    child_env = os.environ.copy()
    child_env["PYTHONPATH"] = str(PROJECT_ROOT / "src")
    child_env["PYTHONIOENCODING"] = "utf-8"
    if env:
        child_env.update(env)
    proc = subprocess.run(
        [sys.executable, "-m", "rxrec", *args],
        cwd=str(PROJECT_ROOT),
        env=child_env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return (proc.stdout + proc.stderr).rstrip("\n")


def render_xlsx(xlsx_path: Path, name: str, *, max_rows: int = 16) -> Path:
    """用真实导出的 XLSX 单元格与底色画首屏（读的是导出包，不是设计稿）。"""
    from openpyxl import load_workbook

    workbook = load_workbook(xlsx_path)
    sheet = workbook.active
    font = _font(12)
    rows = list(sheet.iter_rows(min_row=1, max_row=min(max_rows, sheet.max_row)))
    col_widths: dict[int, int] = {}
    for row in rows:
        for cell in row:
            col_widths[cell.column] = max(col_widths.get(cell.column, 0), len(str(cell.value or "")))
    # 用令牌里的列宽做视觉上限，避免某些长备注列把整张图撑爆
    display_widths = {c: min(max(w, 8), 22) for c, w in col_widths.items()}
    col_x = {c: PAD_X + sum(display_widths[k] + 2 for k in sorted(display_widths) if k < c) * 7 for c in sorted(display_widths)}
    char_w = 7
    line_h = 24
    width = max(700, PAD_X * 2 + sum(display_widths.values()) * char_w + 2 * len(display_widths))
    height = PAD_Y * 2 + len(rows) * line_h
    image = Image.new("RGB", (width, height), BG)
    draw = ImageDraw.Draw(image)
    for row in rows:
        for cell in row:
            value = str(cell.value or "")
            if len(value) > display_widths[cell.column]:
                value = value[: display_widths[cell.column] - 1] + "…"
            fill = cell.fill.fgColor.rgb if cell.fill and cell.fill.fill_type == "solid" else None
            x = col_x[cell.column]
            y = PAD_Y + (cell.row - 1) * line_h
            if fill and isinstance(fill, str) and len(fill) == 8 and not fill.upper().startswith("00"):
                rgb = tuple(int(fill[i : i + 2], 16) for i in (2, 4, 6))
                draw.rectangle([x - 2, y - 2, x + len(value) * char_w + 2, y + line_h - 3], fill=rgb)
            draw.text((x, y), value, font=font, fill=FG)
    workbook.close()
    SHOTS.mkdir(parents=True, exist_ok=True)
    path = SHOTS / name
    image.save(path)
    return path


def main() -> int:
    inbox = PROJECT_ROOT / "tests" / "samples" / "inbox"
    out = Path("/tmp/rxrec-screenshots-out")

    # 1. 主屏满数据：真跑 assemble
    full = run_cli(["assemble", "--inbox", str(inbox), "--out", str(out)])
    print(render_terminal(full, "01-assemble-full.png", title=f"rxrec assemble --inbox {inbox} --out {out}"))

    # 找刚生成的导出包
    packages = sorted(out.glob("PX-*")) if out.exists() else []
    if packages:
        print(render_xlsx(packages[-1] / "review_table.xlsx", "05-xlsx-review-table.png"))

    # 2. 空态：空投递目录 + 显式 patient/batch
    empty_dir = Path("/tmp/rxrec-empty-inbox")
    empty_dir.mkdir(parents=True, exist_ok=True)
    (empty_dir / "_inbox_meta.json").write_text(
        '{"patient_ref":"PX-EMPTY","batch_ref":"B-EMPTY"}', encoding="utf-8"
    )
    empty = run_cli(["assemble", "--inbox", str(empty_dir), "--out", str(out)])
    print(render_terminal(empty, "02-assemble-empty.png", title="rxrec assemble --inbox <空目录> --out out"))

    # 3. 错态：缺 patient/batch 元信息
    bad_dir = Path("/tmp/rxrec-bad-inbox")
    bad_dir.mkdir(parents=True, exist_ok=True)
    error = run_cli(["assemble", "--inbox", str(bad_dir), "--out", str(out)])
    print(render_terminal(error, "03-assemble-error.png", title="rxrec assemble --inbox <缺元信息目录> --out out"))

    # 4. doctor（模型端点未配置 → 降级提示）
    doctor = run_cli(["doctor"])
    print(render_terminal(doctor, "04-doctor.png", title="rxrec doctor"))

    print(f"真实运行截图已采集到 {SHOTS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
