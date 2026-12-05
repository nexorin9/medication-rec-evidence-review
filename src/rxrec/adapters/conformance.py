"""三路取数一致性对拍器。

对齐源仓 ``headroom-parity`` 的 Match / Diff / Skipped 三态范式：
同一份样例内容分别经 A（区域平台）/ B（本院 HIS 视图）/ C（文件投递）取数，
产出内部结构逐字段相等。差异清单指出「哪一路哪个字段不等，期望 vs 实际」。

行号锚点口径映射写进 ``evidence_refs.source``：三条路各自的 ``source_ref.file``
就是证据引用里的 source，行号含义按 ``ANCHOR_CONVENTIONS`` 区分——文件投递是物理行、
接口是记录序号、视图是结果集序号；锚点不参与字段值比对，按口径映射后核对。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from rxrec.adapters.base import BatchParseResult, MedicationEntry

#: 三态（与 headroom-parity 的 ComparisonOutcome 对齐）
class CompareState(str, Enum):
    MATCH = "Match"
    DIFF = "Diff"
    SKIPPED = "Skipped"


#: 对拍三路代号：compare_entries(a, b, c) 的入参顺序即 A/B/C
ROUTE_A = "regional_http"
ROUTE_B = "his_view"
ROUTE_C = "file_drop"
ROUTES: tuple[str, ...] = (ROUTE_A, ROUTE_B, ROUTE_C)

#: 逐字段比对的 13 个契约字段（A 为期望值；B/C 与之逐字段相等）
COMPARED_FIELDS: tuple[str, ...] = (
    "drug_code",
    "drug_name",
    "generic_name",
    "spec",
    "strength",
    "dose_value",
    "dose_unit",
    "freq_code",
    "route",
    "start_date",
    "days",
    "source_org_code",
)

#: 路由专属字段：不比字段值，按口径留痕（Skipped）
SKIPPED_FIELDS: dict[str, str] = {
    "source_type": "来源类型按取数路由区分，不属于药品内容",
    "raw_text": "原文措辞随来源形态不同而不同，按原文留痕不比对",
    "source_ref": "行号锚点口径不同，见 anchor_conventions",
}

#: 行号锚点口径：evidence_refs.source（即 source_ref.file）→ 行号含义
ANCHOR_CONVENTIONS: dict[str, str] = {
    ROUTE_A: "接口记录序号",
    ROUTE_B: "视图结果集序号",
    ROUTE_C: "物理行",
}


@dataclass(frozen=True)
class FieldDiff:
    """一条字段差异：哪一路、哪个字段、期望值 vs 实际值。"""

    route: str
    field: str
    expected: str
    actual: str

    def render(self) -> str:
        return f"{self.route}.{self.field}：期望={self.expected!r}，实际={self.actual!r}"


@dataclass(frozen=True)
class SkippedField:
    """一个按口径留痕而未参与比对的字段。"""

    field: str
    reason: str


@dataclass
class ConformanceReport:
    """一次对拍的汇总报告。"""

    matched: list[str] = field(default_factory=list)
    diffs: list[FieldDiff] = field(default_factory=list)
    skipped: list[SkippedField] = field(default_factory=list)
    #: 路由 → 行号锚点（写进 evidence_refs.source 的口径）
    anchor_lines: dict[str, int] = field(default_factory=dict)
    anchor_conventions: dict[str, str] = field(default_factory=dict)

    @property
    def is_clean(self) -> bool:
        return not self.diffs

    def diff_lines(self) -> list[str]:
        """差异清单：每行一条「哪路哪个字段不等，期望 vs 实际」。"""
        return [item.render() for item in self.diffs]

    def as_dict(self) -> dict[str, object]:
        return {
            "matched": list(self.matched),
            "diffs": [item.render() for item in self.diffs],
            "skipped": [{"field": s.field, "reason": s.reason} for s in self.skipped],
            "anchor_lines": dict(self.anchor_lines),
            "anchor_conventions": dict(self.anchor_conventions),
            "clean": self.is_clean,
        }


def compare_entries(
    a: MedicationEntry,
    b: MedicationEntry,
    c: MedicationEntry,
) -> ConformanceReport:
    """逐字段对拍 A/B/C 三条路产出的同一条用药记录。

    A 为期望值，B/C 与之逐字段相等才判 Match；任一字段不等即 Diff；
    路由专属字段判 Skipped 并记录口径映射。
    """
    report = ConformanceReport()
    entries = dict(zip(ROUTES, (a, b, c)))

    for field_name in COMPARED_FIELDS:
        expected = getattr(a, field_name)
        field_diffs = [
            FieldDiff(route=route, field=field_name, expected=expected, actual=getattr(entries[route], field_name))
            for route in ROUTES[1:]
            if getattr(entries[route], field_name) != expected
        ]
        if field_diffs:
            report.diffs.extend(field_diffs)
        else:
            report.matched.append(field_name)

    report.skipped = [
        SkippedField(field=name, reason=reason) for name, reason in SKIPPED_FIELDS.items()
    ]
    report.anchor_lines = {
        route: entries[route].source_ref.line_no for route in ROUTES
    }
    report.anchor_conventions = {
        entries[route].source_ref.file: ANCHOR_CONVENTIONS[route] for route in ROUTES
    }
    return report


def compare_batches(
    a: BatchParseResult,
    b: BatchParseResult,
    c: BatchParseResult,
) -> list[ConformanceReport]:
    """按条目顺序逐条对拍三批取数产物；条目数不等即抛，不静默跳过。"""
    if not (len(a.entries) == len(b.entries) == len(c.entries)):
        raise ValueError(
            "三路条目数不等，无法对拍："
            f"A={len(a.entries)} B={len(b.entries)} C={len(c.entries)}"
        )
    return [compare_entries(x, y, z) for x, y, z in zip(a.entries, b.entries, c.entries)]


__all__ = [
    "CompareState",
    "ROUTE_A",
    "ROUTE_B",
    "ROUTE_C",
    "ROUTES",
    "COMPARED_FIELDS",
    "SKIPPED_FIELDS",
    "ANCHOR_CONVENTIONS",
    "FieldDiff",
    "SkippedField",
    "ConformanceReport",
    "compare_entries",
    "compare_batches",
]
