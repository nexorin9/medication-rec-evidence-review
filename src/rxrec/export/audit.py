"""审计流水：每条判定一行，谁在什么时候按哪条依据判的。

``audit.jsonl`` 是药事管理与药物治疗学委员会抽查、内审追溯时唯一要看的文件，
所以每行必须自带四样东西：**规则号 + 文号条款 + 证据行号 + 时间戳**，
缺一样追溯链就断了。模型调用号也一并落上——将来这条结论是模型召回的，
要能反查是哪一次调用。

审计条目数与 findings 条数一一对应（断言在测试里），
多一条少一条都意味着「有判定没留痕」或「有留痕没判定」。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Iterable, Sequence

from rxrec.findings.model import Finding


def _now_iso() -> str:
    """本地时间戳（统一 ``YYYY-MM-DDTHH:MM:SS`` 写法）。"""
    return datetime.now().replace(microsecond=0).isoformat()


def make_audit_id(finding_id: str, basis_rule_id: str) -> str:
    """审计条目 ID：由 finding 与规则算出，稳定可复算。"""
    digest = hashlib.sha256(f"{finding_id}|{basis_rule_id}".encode("utf-8")).hexdigest()
    return f"A-{digest[:10]}"


def build_audit_entries(
    findings: Sequence[Finding],
    *,
    model_call_ids: dict[str, str] | None = None,
    timestamp: str | None = None,
) -> list[dict[str, object]]:
    """把判定摊成审计条目（一条判定一行）。

    ``model_call_ids`` 按 finding_id 给模型调用号；没有模型参与的判定留空串——
    空串表示「这条不是模型召回的」，不是「忘了填」。
    """
    stamp = timestamp or _now_iso()
    call_ids = model_call_ids or {}
    entries: list[dict[str, object]] = []
    for finding in findings:
        entries.append(
            {
                "audit_id": make_audit_id(finding.finding_id, finding.basis_rule_id),
                "finding_id": finding.finding_id,
                "timestamp": stamp,
                "basis_rule_id": finding.basis_rule_id,
                "basis_doc": finding.basis_doc,
                "basis_clause": finding.basis_clause,
                "basis_text": finding.basis_text,
                "issue_type": finding.issue_type,
                "severity": finding.severity,
                "verdict": finding.verdict,
                "drug_code": finding.drug_code,
                "generic_name": finding.generic_name,
                "source_org_codes": list(finding.source_org_codes),
                "evidence_refs": [ref.as_dict() for ref in finding.evidence_refs],
                "model_call_id": call_ids.get(finding.finding_id, ""),
                "reviewer": finding.reviewer,
                "review_status": finding.review_status,
            }
        )
    return entries


def write_audit_jsonl(path: Path, entries: Iterable[dict[str, object]]) -> Path:
    """写审计流水（每行一个 JSON 对象）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for entry in entries:
            handle.write(json.dumps(entry, ensure_ascii=False, sort_keys=True))
            handle.write("\n")
    return path


def read_audit_jsonl(path: Path) -> list[dict[str, object]]:
    """读回审计流水（回查与测试用）。"""
    rows: list[dict[str, object]] = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


__all__ = [
    "build_audit_entries",
    "make_audit_id",
    "read_audit_jsonl",
    "write_audit_jsonl",
]
