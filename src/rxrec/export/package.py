"""导出包落盘器：七件套一次写齐，写完再扫一遍脱敏。

导出包是本产品**唯一**的交付物——药师把它拿走、内审拿它复现。
所以结构是定死的：

    out/<patient_ref>-<batch_ref>/
    ├── review_table.csv        固定列序、UTF-8 带 BOM（Excel 双击不乱码）
    ├── review_table.xlsx       冻结首行 + autofilter + 三档底色
    ├── findings.jsonl          机器可读判定集
    ├── evidence_index.json     定位串 → 留底文件 → 原文行
    ├── origins/                原文留底（逐字节副本）
    ├── audit.jsonl             每条判定一行审计
    └── manifest.json           输入指纹 / 规则版本 / 模型统计 / 各路取数结果

落盘顺序有讲究：先写产物，再写清单（清单要记产物的指纹），
最后扫脱敏——**扫不过就不留包**（把带患者信息的包留在磁盘上比报错更糟）。
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Sequence

from rxrec.adapters.base import BatchParseResult
from rxrec.engine.errors import RedactionError
from rxrec.export.audit import build_audit_entries, write_audit_jsonl
from rxrec.export.evidence_index import build_evidence_index, write_evidence_index
from rxrec.export.findings_jsonl import write_findings_jsonl
from rxrec.export.manifest import ModelStats, attach_artifacts, build_manifest, write_manifest
from rxrec.export.origins import ORIGINS_DIRNAME, write_origins
from rxrec.export.redact import describe_hits, scan_package
from rxrec.export.review_table import write_review_table_csv, write_review_table_xlsx
from rxrec.findings.model import Finding

#: 导出包结构（相对包根的路径）；顺序即写入顺序，也是清单里产物清单的顺序
PACKAGE_FILES: tuple[str, ...] = (
    "review_table.csv",
    "review_table.xlsx",
    "findings.jsonl",
    "evidence_index.json",
    "audit.jsonl",
    "manifest.json",
)

#: 清单里登记指纹的产物（manifest.json 自己不在其中——不能自指）
_ARTIFACT_FILES: tuple[str, ...] = (
    "review_table.csv",
    "review_table.xlsx",
    "findings.jsonl",
    "evidence_index.json",
    "audit.jsonl",
    f"{ORIGINS_DIRNAME}/index.json",
)


def package_dir_for(out: Path, patient_ref: str, batch_ref: str) -> Path:
    """导出包目录名：``<patient_ref>-<batch_ref>``。"""
    return Path(out) / f"{patient_ref}-{batch_ref}"


def write_export_package(
    *,
    package_dir: Path,
    inbox: Path,
    patient_ref: str,
    batch_ref: str,
    findings: Sequence[Finding],
    batch: BatchParseResult,
    model_stats: ModelStats | None = None,
    tool_version: str = "",
) -> dict[str, object]:
    """写出一个完整导出包，返回落盘摘要。

    脱敏自检不过时抛 :class:`RedactionError`，并把刚写出来的包删掉——
    留一个夹带患者可识别信息的包在磁盘上，比报错更糟。
    """
    package_dir = Path(package_dir)
    package_dir.mkdir(parents=True, exist_ok=True)

    # 1. 判定集与审查表
    write_findings_jsonl(package_dir / "findings.jsonl", list(findings))
    write_review_table_csv(package_dir / "review_table.csv", list(findings))
    write_review_table_xlsx(package_dir / "review_table.xlsx", list(findings))

    # 2. 原文留底（逐字节副本）
    _origins_dir, origins_index = write_origins(package_dir, Path(inbox), batch.sources)
    origin_files = {
        source: str(entry["origin_file"])
        for source, entry in origins_index.items()
    }

    # 3. 证据检索索引
    raw_lines = {(source, line_no): text for source, line_no, text in batch.index.items()}
    index_payload = build_evidence_index(
        findings,
        patient_ref=patient_ref,
        batch_ref=batch_ref,
        origin_files=origin_files,
        raw_lines=raw_lines,
    )
    write_evidence_index(package_dir / "evidence_index.json", index_payload)

    # 4. 审计流水（一条判定一行）
    audit_entries = build_audit_entries(list(findings))
    write_audit_jsonl(package_dir / "audit.jsonl", audit_entries)

    # 5. 清单（最后写：它要记前面产物的指纹）
    input_files = [
        (Path(inbox) / summary.source, summary.source_org_code) for summary in batch.sources
    ]
    manifest = build_manifest(
        patient_ref=patient_ref,
        batch_ref=batch_ref,
        input_files=input_files,
        sources=batch.sources,
        counts={
            "findings": len(findings),
            "entries": len(batch.entries),
            "sources": len(batch.sources),
            "audit_entries": len(audit_entries),
            "evidence_entries": int(index_payload["count"]),
        },
        model_stats=model_stats,
        tool_version=tool_version,
    )
    attach_artifacts(manifest, package_dir, _ARTIFACT_FILES)
    write_manifest(package_dir / "manifest.json", manifest)

    # 6. 脱敏自检：整个导出包（含留底）扫一遍
    hits = scan_package(package_dir)
    if hits:
        shutil.rmtree(package_dir, ignore_errors=True)
        raise RedactionError(
            "脱敏自检未通过：导出包里出现了患者可识别信息",
            hits=describe_hits(hits),
            hint="导出包已删除；请确认投递材料已脱敏后重投",
        )

    return {
        "package_dir": str(package_dir),
        "files": list(PACKAGE_FILES),
        "redaction_hits": 0,
        "manifest": manifest,
        "audit_entries": len(audit_entries),
    }


__all__ = ["PACKAGE_FILES", "package_dir_for", "write_export_package"]
