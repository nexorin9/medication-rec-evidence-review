"""证据检索索引：把「结论里的行号」串成「原文留底里的那一行」。

药师在 Excel 里看到的是 ``外院处方_脱敏样例.xlsx:6`` 这样的定位串；
本索引让它可查：

    定位串 → 留底文件 → 原文行

每条索引项同时带该行的内容指纹（``line_sha256``）——留底文件被换掉时，
指纹对不上就说明「结论指向的原文已经不在了」，不能装作还能查。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Sequence

from rxrec.engine.errors import EvidenceMismatchError
from rxrec.findings.model import Finding
from rxrec.store.origins import OriginStore, resolve

#: 索引结构版本
EVIDENCE_INDEX_VERSION = 1
#: 原文标记定界符（与 store.origins 的 marker_for 一致）
_ORIGIN_PREFIX = "<<origin:"
_ORIGIN_SUFFIX = ">>"


def line_digest(text: str) -> str:
    """原文行的内容指纹（UTF-8 字节的 SHA-256）。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_evidence_index(
    findings: Sequence[Finding],
    *,
    patient_ref: str = "",
    batch_ref: str = "",
    origin_files: dict[str, str] | None = None,
    raw_lines: dict[tuple[str, int], str] | None = None,
) -> dict[str, object]:
    """构建证据检索索引。

    ``origin_files`` 是来源文件名 → 留底文件相对路径的映射；
    ``raw_lines`` 是 (来源文件, 行号) → 原文行的映射，用于算内容指纹。
    两者缺一时索引仍能生成，只是没有留底定位与内容指纹。
    """
    origins = origin_files or {}
    lines = raw_lines or {}

    entries: dict[str, dict[str, object]] = {}
    for finding in findings:
        for ref in finding.evidence_refs:
            marker = ref.locator
            entry = entries.get(marker)
            if entry is None:
                raw = lines.get((ref.source, ref.line_no), "")
                entry = {
                    "marker": marker,
                    "source": ref.source,
                    "line_no": ref.line_no,
                    "field": ref.field,
                    "excerpt": ref.excerpt,
                    "line_sha256": line_digest(raw) if raw else "",
                    "origin_file": origins.get(ref.source, ""),
                    "finding_ids": [],
                }
                entries[marker] = entry
            finding_ids = entry["finding_ids"]
            assert isinstance(finding_ids, list)
            if finding.finding_id not in finding_ids:
                finding_ids.append(finding.finding_id)

    ordered = [entries[key] for key in sorted(entries)]
    return {
        "version": EVIDENCE_INDEX_VERSION,
        "patient_ref": patient_ref,
        "batch_ref": batch_ref,
        "count": len(ordered),
        "entries": ordered,
    }


def write_evidence_index(path: Path, payload: dict[str, object]) -> Path:
    """写证据检索索引。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def read_evidence_index(path: Path) -> dict[str, object]:
    """读回证据检索索引。"""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def origin_marker_from_text(text: str) -> str | None:
    """从一段文本里取出第一个原文标记；没有则返回 None。"""
    start = text.find(_ORIGIN_PREFIX)
    if start < 0:
        return None
    end = text.find(_ORIGIN_SUFFIX, start + len(_ORIGIN_PREFIX))
    if end < 0:
        return None
    return text[start : end + len(_ORIGIN_SUFFIX)]


def build_index_from_origins(
    findings: Sequence[Finding],
    origin_store: OriginStore,
    *,
    patient_ref: str = "",
    batch_ref: str = "",
) -> dict[str, object]:
    """从原文留底库构建 marker → key → source/line_no 索引。

    只处理证据引用里带 ``<<origin:HASH>>`` 标记的条目；其余证据仍由
    :func:`build_evidence_index` 负责。每个 marker 都必须能反解到原文行——
    解析不到或行号越界立即报错，不生成「看着能点其实点不开」的索引。
    """
    entries: dict[str, dict[str, object]] = {}
    for finding in findings:
        for ref in finding.evidence_refs:
            marker = origin_marker_from_text(ref.source) or origin_marker_from_text(ref.locator)
            if marker is None:
                continue
            if marker in entries:
                finding_ids = entries[marker]["finding_ids"]
                assert isinstance(finding_ids, list)
                if finding.finding_id not in finding_ids:
                    finding_ids.append(finding.finding_id)
                continue

            key = resolve(marker)
            record = origin_store.lookup(marker)
            lines = record.payload.splitlines()
            if not (1 <= ref.line_no <= len(lines)):
                raise EvidenceMismatchError(
                    "原文标记可解析但行号越界",
                    source=ref.source,
                    line_no=ref.line_no,
                )
            entries[marker] = {
                "marker": marker,
                "key": key,
                "source": ref.source,
                "line_no": ref.line_no,
                "field": ref.field,
                "line_sha256": line_digest(lines[ref.line_no - 1]),
                "finding_ids": [finding.finding_id],
            }

    ordered = [entries[key] for key in sorted(entries)]
    return {
        "version": EVIDENCE_INDEX_VERSION,
        "patient_ref": patient_ref,
        "batch_ref": batch_ref,
        "count": len(ordered),
        "entries": ordered,
    }


__all__ = [
    "EVIDENCE_INDEX_VERSION",
    "build_evidence_index",
    "build_index_from_origins",
    "line_digest",
    "origin_marker_from_text",
    "read_evidence_index",
    "write_evidence_index",
]
