"""判定结果的数据结构。

一条 finding = 一个问题 + 一条依据 + 可点回原文的证据。

字段命名沿用源产品主路径的「阶段式枚举 + 显式状态」风格，但状态由人工勾选推进：
模型与工具**永不**自动确认、永不自动写回。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from rxrec.findings.evidence import EvidenceRef

#: 复核单里每条 finding 的初始复核状态：等药师勾选
REVIEW_STATUS_PENDING = "待确认"

#: 判定态（引擎给出的结论）与复核状态（药师勾选的那一格）是两条轴，不混用。
#: 判定态决定审查表底色；复核状态是药师手填的那一格。
VERDICTS: tuple[str, ...] = ("flagged", "cleared", "undecidable", "out_of_scope")

#: 判定态 → 初始复核状态（药师勾选前那一格显示什么）
#:
#: 注意措辞：``cleared`` 写成「规则未命中」而不是「已确认」——
#: 规则没命中不等于药师核过，更不等于模型替人做了决定。
_INITIAL_REVIEW_STATUS: dict[str, str] = {
    "flagged": REVIEW_STATUS_PENDING,
    "undecidable": "待人工判断",
    "cleared": "规则未命中",
    "out_of_scope": "不适用",
}


def initial_review_status(verdict: str) -> str:
    """判定态 → 初始复核状态。判不出绝不会被写成「无问题」。"""
    try:
        return _INITIAL_REVIEW_STATUS[verdict]
    except KeyError as exc:
        raise KeyError(f"判定态 {verdict} 不在取值域内") from exc


def make_finding_id(rule_id: str, parts: list[str]) -> str:
    """由规则号与关键定位要素算出稳定 ID（同输入两次跑出同一 ID）。"""
    digest = hashlib.sha256("|".join([rule_id, *sorted(parts)]).encode("utf-8")).hexdigest()
    return f"F-{digest[:10]}"


@dataclass
class Finding:
    """一条待人工复核的判定结论。"""

    issue_type: str
    severity: str
    basis_rule_id: str
    basis_file: str
    basis_title: str
    basis_doc: str
    basis_clause: str
    basis_excerpt: str
    drug_code: str
    drug_name: str
    generic_name: str
    source_org_codes: list[str]
    spec: str = ""
    dose: str = ""
    freq: str = ""
    days: str = ""
    drug_names: list[str] = field(default_factory=list)
    evidence_refs: list[EvidenceRef] = field(default_factory=list)
    finding_id: str = ""
    #: 判定态：引擎给的结论（flagged / cleared / undecidable / out_of_scope）
    verdict: str = "flagged"
    review_status: str = ""
    reviewer: str = ""
    suggestion_draft: str = ""

    def __post_init__(self) -> None:
        if not self.finding_id:
            self.finding_id = make_finding_id(
                self.basis_rule_id,
                [*self.source_org_codes, *(ref.locator for ref in self.evidence_refs)],
            )
        if not self.review_status:
            self.review_status = initial_review_status(self.verdict)

    @property
    def basis_text(self) -> str:
        """依据条款的人读写法：《规范名》文号 条款。"""
        return f"《{self.basis_title}》{self.basis_doc} {self.basis_clause}"

    def as_dict(self) -> dict[str, object]:
        return {
            "finding_id": self.finding_id,
            "issue_type": self.issue_type,
            "severity": self.severity,
            "basis_rule_id": self.basis_rule_id,
            "basis_file": self.basis_file,
            "basis_doc": self.basis_doc,
            "basis_clause": self.basis_clause,
            "basis_excerpt": self.basis_excerpt,
            "basis_text": self.basis_text,
            "drug_code": self.drug_code,
            "drug_name": self.drug_name,
            "drug_names": list(self.drug_names),
            "generic_name": self.generic_name,
            "source_org_codes": list(self.source_org_codes),
            "spec": self.spec,
            "dose": self.dose,
            "freq": self.freq,
            "days": self.days,
            "evidence_refs": [ref.as_dict() for ref in self.evidence_refs],
            "verdict": self.verdict,
            "review_status": self.review_status,
            "reviewer": self.reviewer,
            "suggestion_draft": self.suggestion_draft,
        }


__all__ = [
    "Finding",
    "REVIEW_STATUS_PENDING",
    "VERDICTS",
    "initial_review_status",
    "make_finding_id",
]
