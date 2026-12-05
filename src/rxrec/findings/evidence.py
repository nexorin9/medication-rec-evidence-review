"""行号级证据链：每条结论都要能点回原文行。

对应源产品主路径中「结论只带引用标记，原文按需取回」的机制
（github_ref/headroom/crates/headroom-core/src/ccr/mod.rs 的 `marker_for`），
在本产品里升级为行号级证据引用：

    evidence_refs = [{source, line_no, field, excerpt}]

**硬约束**：``excerpt`` 必须是原文行的**连续子串**。不跨行拼接、不改写、
不省略中间内容——否则药师按图索骥点回原文时对不上，结论就等于没有出处。

三态定位：

* 定位成功：excerpt ⊂ 原文行，正常出结论；
* 定位可疑（截断 / 跨行 / 字段被加工过）：标 ``evidence_unverified=True``，
  由判定内核把该条落 ``undecidable``，不冒充已核实；
* 定位失败（字段值在原文行里根本找不到）：抛 ``EvidenceMismatchError``，
  异常里带 source 与行号，不静默丢行。
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from rxrec.adapters.base import TRUNCATION_MARK, SourceIndex
from rxrec.engine.errors import EvidenceMismatchError

#: 摘录长度上限（超出只取首段，仍是原文行的连续子串）
EXCERPT_MAX_LEN = 120
#: 取数通道口径（evidence_refs.source 可写成 "file_drop:文件名"）
KNOWN_ROUTES: tuple[str, ...] = ("file_drop", "regional_http", "his_view")


def _index_source(source: str) -> str:
    """去掉通道前缀，还原成 SourceIndex 里登记的原始文件名。"""
    route, sep, rest = source.partition(":")
    return rest if sep and route in KNOWN_ROUTES else source


@dataclass(frozen=True)
class EvidenceRef:
    """一条行号级证据引用。

    ``evidence_unverified`` / ``truncated`` 是可选状态位（默认 False），
    加在末尾，不改变原有四个位置参数的顺序与含义。
    """

    source: str
    line_no: int
    field: str
    excerpt: str
    #: 定位可疑：摘录不是原文行的严格连续子串（截断或跨行），必须落 undecidable
    evidence_unverified: bool = False
    #: 摘录做过首尾保留截断
    truncated: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "source": self.source,
            "line_no": self.line_no,
            "field": self.field,
            "excerpt": self.excerpt,
            "evidence_unverified": self.evidence_unverified,
            "truncated": self.truncated,
        }

    @property
    def locator(self) -> str:
        """人类可读的定位串：文件名:行号。"""
        return f"{self.source}:{self.line_no}"


def _head_tail_lengths(max_len: int) -> tuple[int, int]:
    """首尾保留时各自的长度预算。"""
    budget = max_len - len(TRUNCATION_MARK)
    if budget <= 2:
        return max(1, max_len), 0
    head_len = budget // 2
    return head_len, budget - head_len


def build_excerpt_with_flag(
    raw_line: str, value: str, *, max_len: int = EXCERPT_MAX_LEN
) -> tuple[str, bool, bool]:
    """从原文行取摘录，并返回 ``(excerpt, truncated, unverified)``。

    * 只截该字段所在行的子串，不跨行拼接、不改写；
    * 直接命中且未超长：原文连续子串，``truncated=False, unverified=False``；
    * 超长：优先「首段 + 截断标记 + 末段」，仅当这一整串仍是原文行的连续子串
      才可用；否则退回首段并标 ``unverified=True``（定位可疑，落 undecidable）；
    * 字段值被加工过（含截断标记）：同上，末段不在同一行则退回首段并标可疑；
    * 字段值完全找不到：抛 ``EvidenceMismatchError``（由调用方补 source 与行号）。
    """
    if not raw_line:
        raise EvidenceMismatchError("证据定位失败：原文行为空")
    if not value:
        raise EvidenceMismatchError("证据定位失败：字段值为空，无法定位原文")

    head_len, tail_len = _head_tail_lengths(max_len)
    mark = TRUNCATION_MARK

    # 情形一：字段值整串就在这一行里
    if value in raw_line:
        start = raw_line.index(value)
        if len(value) <= max_len:
            return raw_line[start : start + max_len], False, False
        head = value[:head_len]
        tail = value[-tail_len:] if tail_len else ""
        combined = head + mark + tail
        if combined in raw_line:
            return combined, True, False
        # 首尾拼接不再是原文连续子串：退回首段并标可疑
        return raw_line[start : start + head_len], True, True

    # 情形二：字段值被加工过（adapter 截断后留下截断标记），首段/末段原本分行存放
    if mark in value:
        head, _, tail = value.partition(mark)
        head = head[:head_len]
        tail = tail[-tail_len:] if tail_len else ""
        combined = head + mark + tail
        if combined in raw_line:
            return combined, True, False
        if head and head in raw_line:
            index = raw_line.index(head)
            return raw_line[index : index + len(head)], True, True
        raise EvidenceMismatchError("证据定位失败：截断字段的首段不在原文行中")

    # 情形三：字段值跨行（本行只有前缀）——前缀够长才认作可疑，否则定位失败
    for probe_len in range(min(len(value), max_len), 3, -1):
        probe = value[:probe_len]
        if probe in raw_line:
            index = raw_line.index(probe)
            return raw_line[index : index + probe_len], True, True
    raise EvidenceMismatchError("证据定位失败：字段值在原文行中找不到")


def build_excerpt(raw_line: str, value: str, *, max_len: int = EXCERPT_MAX_LEN) -> str:
    """从原文行里取一段**连续子串**作为摘录（保持原有 API 与行为）。"""
    excerpt, _truncated, _unverified = build_excerpt_with_flag(raw_line, value, max_len=max_len)
    return excerpt


def make_evidence_ref(
    *,
    source: str,
    line_no: int,
    field: str,
    raw_line: str,
    value: str,
    max_len: int = EXCERPT_MAX_LEN,
) -> EvidenceRef:
    """构造并校验一条证据引用；摘录不是原文行的子串即标可疑或判失败。"""
    try:
        excerpt, truncated, unverified = build_excerpt_with_flag(raw_line, value, max_len=max_len)
    except EvidenceMismatchError as exc:
        raise EvidenceMismatchError(
            "证据定位失败：字段值在原文行中找不到",
            source=source,
            line_no=line_no,
        ) from exc
    if excerpt not in raw_line and not unverified:
        raise EvidenceMismatchError(
            "证据定位失败：摘录不是原文行的子串",
            source=source,
            line_no=line_no,
        )
    return EvidenceRef(
        source=source,
        line_no=line_no,
        field=field,
        excerpt=excerpt,
        evidence_unverified=unverified,
        truncated=truncated,
    )


def make_unverified_evidence_ref(
    source: str,
    line_no: int,
    field: str,
    value: str,
    *,
    reason: str = "",
    max_len: int = EXCERPT_MAX_LEN,
) -> EvidenceRef:
    """构造一条「定位可疑」的证据引用：不静默丢，也不伪装成已核实。

    用于缺行号、原文行不在索引中等场景；调用方必须把该条判定落 ``undecidable``。
    ``reason`` 只出现在对象备注里，不写日志（载荷不入日志）。
    """
    return EvidenceRef(
        source=source or "(unknown)",
        line_no=line_no,
        field=field,
        excerpt=value[:max_len],
        evidence_unverified=True,
        truncated=len(value) > max_len,
    )


def make_routed_evidence_ref(
    *,
    route: str,
    source: str,
    line_no: int,
    field: str,
    raw_line: str,
    value: str,
    max_len: int = EXCERPT_MAX_LEN,
) -> EvidenceRef:
    """带取数通道标注的证据引用：source 形如 ``file_drop:文件名``。

    行号统一按物理行号（三路 adapter 一致）；route 只标注「从哪条路取到的」。
    """
    ref = make_evidence_ref(
        source=source,
        line_no=line_no,
        field=field,
        raw_line=raw_line,
        value=value,
        max_len=max_len,
    )
    return replace(ref, source=f"{route}:{source}" if route else source)


def verify_excerpt(raw_line: str, excerpt: str) -> bool:
    """摘录是否为原文行的子串（批量自检用）。"""
    return bool(excerpt) and excerpt in raw_line


def _classify(ref: EvidenceRef, index: SourceIndex | None) -> tuple[str, str]:
    """返回 (类别, 说明)；类别为 success / suspicious / failed。"""
    origin_source = _index_source(ref.source)
    if index is not None and not index.has(origin_source, ref.line_no):
        return (
            "failed",
            f"{ref.source} 第 {ref.line_no} 行：原文行不在索引中"
            f"（期望片段 {ref.excerpt[:40]!r}，实际片段 无）",
        )
    raw = index.raw_line(origin_source, ref.line_no) if index is not None else ""
    if index is not None and not verify_excerpt(raw, ref.excerpt):
        if ref.evidence_unverified:
            return (
                "suspicious",
                f"{ref.source} 第 {ref.line_no} 行：定位可疑（已标 evidence_unverified）"
                f"（期望片段 {ref.excerpt[:40]!r}，实际片段 {raw[:40]!r}）",
            )
        return (
            "failed",
            f"{ref.source} 第 {ref.line_no} 行：摘录不是原文行子串"
            f"（期望片段 {ref.excerpt[:40]!r}，实际片段 {raw[:40]!r}）",
        )
    if ref.evidence_unverified:
        return "suspicious", f"{ref.source} 第 {ref.line_no} 行：证据链标记为定位可疑"
    return "success", ""


def check_all(findings, index: SourceIndex | None = None) -> list[str]:
    """批量自检：扫描全部 finding 的证据引用，返回失败清单。

    失败清单每条形如 ``文件 第 N 行：期望片段 … 实际片段 …``，便于直接定位。
    标了 ``evidence_unverified`` 的引用算「可疑」不算失败（它已被落 undecidable）。
    """
    failures: list[str] = []
    for finding in findings:
        for ref in finding.evidence_refs:
            category, detail = _classify(ref, index)
            if category == "failed":
                failures.append(detail)
    return failures


def check_all_verbose(findings, index: SourceIndex | None = None) -> dict[str, object]:
    """批量自检的统计版：success / suspicious / failed 三态计数与明细。"""
    stats: dict[str, object] = {
        "success": 0,
        "suspicious": 0,
        "failed": 0,
        "details": {"success": [], "suspicious": [], "failed": []},
    }
    details = stats["details"]
    assert isinstance(details, dict)
    for finding in findings:
        for ref in finding.evidence_refs:
            category, detail = _classify(ref, index)
            stats[category] = int(stats[category]) + 1
            if detail:
                bucket = details[category]
                assert isinstance(bucket, list)
                bucket.append(detail)
    stats["failures"] = list(details["failed"])
    return stats


__all__ = [
    "EvidenceRef",
    "EXCERPT_MAX_LEN",
    "KNOWN_ROUTES",
    "build_excerpt",
    "build_excerpt_with_flag",
    "make_evidence_ref",
    "make_unverified_evidence_ref",
    "make_routed_evidence_ref",
    "verify_excerpt",
    "check_all",
    "check_all_verbose",
]
