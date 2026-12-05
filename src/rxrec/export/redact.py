"""脱敏自检：导出包落地前扫一遍，命中患者可识别信息即报错。

规矩来自 spec.md §10：全程只用假名 ``patient_ref``，**不落患者可识别明细**
（姓名、证件号、住院号、真实处方号、手机号）。导出包与原文留底
（``origins/``）都受本自检约束——留底里留着原文，更不能漏扫。

命中即报错，并指出**文件与行**；命中的内容本身不回显（回显等于把
患者信息抄进日志，与「载荷不入日志」同一条纪律）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

#: 需要扫描的文本类后缀
TEXT_SUFFIXES = {".csv", ".tsv", ".txt", ".json", ".jsonl", ".md", ".log"}

#: 需要按单元格扫描的后缀
_SHEET_SUFFIXES = {".xlsx"}


@dataclass(frozen=True)
class RedactionPattern:
    """一条脱敏规则：代号 + 名称 + 匹配式。"""

    code: str
    label: str
    regex: re.Pattern[str]


#: 脱敏规则表。顺序即报告顺序（先具体后笼统）。
PATTERNS: tuple[RedactionPattern, ...] = (
    RedactionPattern(
        "id_card",
        "身份证号",
        re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
    ),
    RedactionPattern(
        "id_card_label",
        "证件号",
        re.compile(r"(?:身份证号码?|证件号码?|身份证)\s*[:：=]\s*\S+"),
    ),
    RedactionPattern(
        "id_card_15",
        "15 位身份证号",
        re.compile(r"(?<!\d)\d{15}(?!\d)"),
    ),
    RedactionPattern(
        "inpatient_no",
        "住院号",
        re.compile(r"(?:住院流水号|住院号|病案首页号|病案号)\s*[:：=]\s*\S+"),
    ),
    RedactionPattern(
        "rx_no",
        "处方号",
        re.compile(r"(?:处方流水号|处方笺号|处方号)\s*[:：=]\s*\S+"),
    ),
    RedactionPattern(
        "phone",
        "手机号",
        re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    ),
    RedactionPattern(
        "phone_label",
        "联系电话",
        re.compile(r"(?:联系电话|手机号码?|手机号|手机)\s*[:：=]\s*\S+"),
    ),
    RedactionPattern(
        "name",
        "姓名",
        re.compile(r"(?:患者姓名|病人姓名|患者|病人|姓名)\s*[:：=]\s*[^\s,，;；|\"、]{2,24}"),
    ),
)

#: CSV 表头里出现即视为含姓名列（表头单独出现时没有冒号，靠标签识别）
NAME_HEADER_TOKENS = ("姓名", "患者名", "病人名")


@dataclass(frozen=True)
class RedactionHit:
    """一处脱敏命中：位置 + 命中哪条规则（不回显命中的内容）。"""

    file: str
    line_no: int
    pattern_code: str
    pattern_label: str

    def describe(self) -> str:
        return f"{self.file} 第 {self.line_no} 行命中「{self.pattern_label}」"

    def as_dict(self) -> dict[str, object]:
        return {
            "file": self.file,
            "line_no": self.line_no,
            "pattern_code": self.pattern_code,
            "pattern_label": self.pattern_label,
        }


def _decode_text(data: bytes) -> str | None:
    """按取数层同一套编码阶梯解码（UTF-8 / UTF-8-BOM / GB18030）。

    留底里存的是原件——外院导出的 CSV 多半是 GB18030，
    只按 UTF-8 读会把整份文件当成二进制跳过，等于没扫。
    """
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def _scan_line(text: str, file: str, line_no: int) -> list[RedactionHit]:
    hits: list[RedactionHit] = []
    for pattern in PATTERNS:
        if pattern.regex.search(text):
            hits.append(
                RedactionHit(
                    file=file,
                    line_no=line_no,
                    pattern_code=pattern.code,
                    pattern_label=pattern.label,
                )
            )
    return hits


def scan_text(text: str, file: str, *, start_line: int = 1) -> list[RedactionHit]:
    """扫描一段文本（逐行）。"""
    hits: list[RedactionHit] = []
    for offset, line in enumerate(text.splitlines()):
        hits.extend(_scan_line(line, file, start_line + offset))
    return hits


def _scan_csv_header(text: str, file: str) -> list[RedactionHit]:
    """CSV 表头单独出现姓名列时也要拦住（表头没有冒号）。"""
    first_line = text.splitlines()[0] if text.splitlines() else ""
    if any(token in first_line for token in NAME_HEADER_TOKENS):
        return [
            RedactionHit(
                file=file,
                line_no=1,
                pattern_code="name_column",
                pattern_label="姓名列",
            )
        ]
    return []


def _scan_xlsx(path: Path, display_name: str) -> list[RedactionHit]:
    """按单元格扫描工作簿（xlsx 是 zip，不能按文本扫）。"""
    from openpyxl import load_workbook

    hits: list[RedactionHit] = []
    workbook = load_workbook(path, data_only=True)
    try:
        for sheet in workbook.worksheets:
            for row in sheet.iter_rows():
                for cell in row:
                    value = cell.value
                    if value is None:
                        continue
                    hits.extend(_scan_line(str(value), display_name, cell.row))
    finally:
        workbook.close()
    return hits


def scan_package(package_dir: Path) -> list[RedactionHit]:
    """扫描整个导出包（含 ``origins/`` 留底），返回命中清单。

    ``package_dir`` 是导出包根目录；报告里的文件名是相对包根的路径。
    """
    package_dir = Path(package_dir)
    hits: list[RedactionHit] = []
    if not package_dir.exists():
        return hits

    for path in sorted(package_dir.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(package_dir).as_posix()
        suffix = path.suffix.lower()
        if suffix in _SHEET_SUFFIXES:
            hits.extend(_scan_xlsx(path, relative))
            continue
        if suffix not in TEXT_SUFFIXES:
            continue
        text = _decode_text(path.read_bytes())
        if text is None:
            # 编码认不出来的二进制文件不做文本匹配（来源材料的编码由取数层处理）
            continue
        hits.extend(scan_text(text, relative))
        if suffix in {".csv", ".tsv"}:
            hits.extend(_scan_csv_header(text, relative))
    return hits


def describe_hits(hits: Iterable[RedactionHit]) -> str:
    """把命中清单写成人能照做的一句话（列出文件与行）。"""
    items = list(hits)
    if not items:
        return ""
    lines = [hit.describe() for hit in items[:5]]
    if len(items) > 5:
        lines.append(f"……另有 {len(items) - 5} 处")
    return "；".join(lines)


__all__ = [
    "NAME_HEADER_TOKENS",
    "PATTERNS",
    "TEXT_SUFFIXES",
    "RedactionHit",
    "RedactionPattern",
    "describe_hits",
    "scan_package",
    "scan_text",
]
