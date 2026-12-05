"""可复现性工具：去掉时间戳后的稳定指纹 + 确定性归档。

导出包要能被内审复现：**同一输入跑两次，除时间戳字段外逐字节一致**。
两处需要这件事：

1. ``manifest.json`` 记录各产物的指纹——指纹要跨批次可比，所以按
   「去掉时间戳字段后的规范化内容」计算，而不是原始字节（原始字节会被
   ``audit.jsonl`` 里的时间戳搅乱，指纹每次都变就失去可比性）；
2. ``review_table.xlsx`` 是 zip 归档，条目自带写入时刻；重写成固定时刻后
   两次跑批的字节完全一致。

对应源产品主路径里「报告落盘」的做法（github_ref/headroom/headroom/evals/__main__.py
的 ``result.save(output)``）：结果落盘成可再次读取、可比对的产物。
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from pathlib import Path
from typing import Any

#: 一律视为「时间戳」的字段名（规范化时替换成占位符）
TIMESTAMP_FIELDS: frozenset[str] = frozenset(
    {
        "created_at",
        "updated_at",
        "generated_at",
        "timestamp",
        "reviewed_at",
        "submitted_at",
    }
)

#: 规范化后时间戳字段的占位值
TIMESTAMP_PLACEHOLDER = "<TIMESTAMP>"

#: zip 条目的固定时刻（1980 是 zip 格式允许的最早年份）
FIXED_ZIP_DATETIME = (1980, 1, 1, 0, 0, 0)

#: 工作簿属性里创建/修改时刻的固定写法（XLSX 的 docProps/core.xml）
FIXED_XLSX_TIMESTAMP = "2000-01-01T00:00:00Z"

#: 归档里需要改写属性时刻的成员
_CORE_PROPERTIES = "docProps/core.xml"

_CREATED_RE = re.compile(r"(<dcterms:created\b[^>]*>)[^<]*(</dcterms:created>)")
_MODIFIED_RE = re.compile(r"(<dcterms:modified\b[^>]*>)[^<]*(</dcterms:modified>)")

#: 原始字节参与比对的文件后缀（二进制与文本一律直接比字节）
_RAW_SUFFIXES = {".csv", ".xlsx", ".txt", ".md", ".tsv"}


def normalize_payload(value: Any) -> Any:
    """递归替换时间戳字段的值（其余内容原样保留）。"""
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if key in TIMESTAMP_FIELDS:
                result[key] = TIMESTAMP_PLACEHOLDER
            else:
                result[key] = normalize_payload(item)
        return result
    if isinstance(value, list):
        return [normalize_payload(item) for item in value]
    return value


def canonical_json(payload: Any) -> str:
    """规范化 JSON 文本：键排序 + 时间戳占位 + 末尾换行。"""
    return json.dumps(normalize_payload(payload), ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def stable_bytes(path: Path) -> bytes:
    """取一个产物的「稳定字节」——去掉时间戳后的规范化表示。

    JSON / JSONL 按规范化文本比较，其余（CSV / XLSX 等）按原始字节比较。
    """
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        return canonical_json(payload).encode("utf-8")
    if suffix == ".jsonl":
        chunks: list[str] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                chunks.append(canonical_json(json.loads(line)))
        return "".join(chunks).encode("utf-8")
    if suffix in _RAW_SUFFIXES:
        return path.read_bytes()
    return path.read_bytes()


def stable_digest(path: Path) -> str:
    """产物指纹（去掉时间戳后的内容 SHA-256）。"""
    return hashlib.sha256(stable_bytes(path)).hexdigest()


def file_digest(path: Path) -> str:
    """文件原始字节的 SHA-256（用于输入材料这类不含时间戳的文件）。"""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _normalize_core_properties(data: bytes) -> bytes:
    """把工作簿属性里的创建/修改时刻改写成固定值。

    openpyxl 在 save() 里强制刷新 ``modified``（writer/excel.py），
    所以只在写文件前设属性是不够的——必须落盘后再改写这一处。
    """
    text = data.decode("utf-8")
    text = _CREATED_RE.sub(rf"\g<1>{FIXED_XLSX_TIMESTAMP}\g<2>", text)
    text = _MODIFIED_RE.sub(rf"\g<1>{FIXED_XLSX_TIMESTAMP}\g<2>", text)
    return text.encode("utf-8")


def normalize_zip_timestamps(path: Path) -> Path:
    """把 zip 归档（XLSX）的条目时刻与工作簿属性时刻改写成固定值。

    两处时刻都会让两次跑批的字节不一致：zip 条目自带写入时刻，
    ``docProps/core.xml`` 里还有 openpyxl 强制刷新的修改时刻。
    """
    path = Path(path)
    with zipfile.ZipFile(path, "r") as source:
        items = [(info, source.read(info.filename)) for info in source.infolist()]

    tmp_path = path.with_name(path.name + ".tmp")
    with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as target:
        for info, data in items:
            if info.filename == _CORE_PROPERTIES:
                data = _normalize_core_properties(data)
            new_info = zipfile.ZipInfo(info.filename, date_time=FIXED_ZIP_DATETIME)
            new_info.compress_type = info.compress_type
            new_info.external_attr = info.external_attr
            new_info.create_system = 0
            target.writestr(new_info, data)
    tmp_path.replace(path)
    return path


__all__ = [
    "FIXED_XLSX_TIMESTAMP",
    "FIXED_ZIP_DATETIME",
    "TIMESTAMP_FIELDS",
    "TIMESTAMP_PLACEHOLDER",
    "canonical_json",
    "file_digest",
    "normalize_payload",
    "normalize_zip_timestamps",
    "stable_bytes",
    "stable_digest",
]
