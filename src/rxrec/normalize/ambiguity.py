"""歧义拒绝与跨机构剂量冲突算子（规则 C2，只出候选，不作结论）。

两处「宁可判不出也不猜」：

1. ``detect_ambiguity`` —— 多候选医保编码 / 同名多规格 / 表述多读法，
   返回 ``ambiguous`` 或 ``unmapped`` 记录与原因；
2. 跨机构剂量冲突 —— 依据《医疗机构处方审核规范》国卫办医发〔2018〕14 号
   第十五条（一）3「处方剂量、用法是否正确」，同成分两机构剂量或频次不一致
   只产出候选 finding，恒 ``needs_manual_review=True``，不自动确认、不自动写回。

差异分级：等价写法（0.5g 与 500mg）不报；相对差在阈值内报 medium 候选；
阈值外报 high 候选。阈值读环境变量 ``RXREC_DOSE_CONFLICT_RATIO``（默认 0.20），
等于阈值按「阈值内」处理（保守，多报一条候选由药师判）。

因 ``Finding`` 是稳定 API，本模块**不改其结构**：``needs_manual_review`` 写入
``suggestion_draft`` 文案，并用 ``finding_id`` 前缀 ``F-C2-`` 标识；
同时以 ``ConflictCandidate(finding, needs_manual_review, severity_level)``
包装结构显式携带该标记。
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from typing import Any

from rxrec.adapters.base import MedicationEntry
from rxrec.engine.errors import RxrecError
from rxrec.findings.evidence import EvidenceRef, make_evidence_ref
from rxrec.findings.model import Finding
from rxrec.normalize.drug_dict import DrugDict, load_drug_dict
from rxrec.normalize.expressions import NormalizeError, parse_dose, parse_unit
from rxrec.normalize.schema import NormalizedEntry
from rxrec.rules.engine import normalize_ingredient, resolve_ingredient
from rxrec.rules.table import SPEC_FILE

#: C2 依据（规则表稳定 API 只有 C1，C2 的依据在本模块内显式钉死）
C2_RULE_ID = "C2"
C2_BASIS_FILE = SPEC_FILE
C2_BASIS_TITLE = "医疗机构处方审核规范"
C2_BASIS_DOC = "国卫办医发〔2018〕14号"
C2_BASIS_CLAUSE = "第十五条（一）3"
C2_BASIS_EXCERPT = "3.处方剂量、用法是否正确，单次处方总量是否符合规定；"

DOSE_CONFLICT_RATIO_ENV = "RXREC_DOSE_CONFLICT_RATIO"
DEFAULT_DOSE_CONFLICT_RATIO = 0.20

_MULTI_SPEC = re.compile(r"[/／]|或|、|以及")
#: 通用名本身含糊（成分/品种/方剂未附）时，属于表述歧义，不是字典未收录
_VAGUE_NAME_MARKS: tuple[str, ...] = (
    "未附", "待核", "未注明", "不详", "待查", "未明", "具体药名", "品种待核", "成分待核",
)


def get_dose_conflict_ratio() -> float:
    """读取 C2 阈值；取值非法即失败，绝不退回一个猜测值。"""
    raw = os.environ.get(DOSE_CONFLICT_RATIO_ENV, "").strip()
    if not raw:
        return DEFAULT_DOSE_CONFLICT_RATIO
    try:
        value = float(raw)
    except ValueError as exc:
        raise RxrecError(f"{DOSE_CONFLICT_RATIO_ENV} 取值非法，须为 0–1 的数字") from exc
    if not 0.0 <= value <= 1.0:
        raise RxrecError(f"{DOSE_CONFLICT_RATIO_ENV} 取值非法，须在 0–1 之间")
    return value


def detect_ambiguity(entry: Any, *, drug_dict: DrugDict | None = None) -> tuple[str, str]:
    """判定一条用药是否存在歧义；返回 ``(status, reason)``。

    status 取值：``ambiguous`` / ``unmapped`` / ``clear``。
    """
    dictionary = drug_dict or load_drug_dict()
    if isinstance(entry, NormalizedEntry):
        name = entry.generic_name
        spec = ""
        warnings = entry.parse_warnings
        raw = entry.raw_excerpt
    elif isinstance(entry, MedicationEntry):
        match = resolve_ingredient(entry)
        name = match.value if match else ""
        spec = entry.spec
        warnings = []
        raw = entry.raw_text
    elif isinstance(entry, dict):
        return detect_ambiguity(MedicationEntry(**{k: v for k, v in entry.items() if k in MedicationEntry.__dataclass_fields__}), drug_dict=dictionary)
    else:
        raise NormalizeError("歧义判定的输入须为 NormalizedEntry / MedicationEntry / 字典")

    if not name:
        return "unmapped", "通用名与药品名称均缺失，无法建立成分键与医保编码映射"
    if any(mark in name for mark in _VAGUE_NAME_MARKS):
        return "ambiguous", "通用名表述含糊（成分/品种/方剂未附或待核），拒绝自动绑定成分键"

    mapping = dictionary.lookup(name)
    if mapping["status"] == "ambiguous":
        return "ambiguous", str(mapping["reason"])
    if mapping["status"] in ("unmapped", "invalid"):
        return "unmapped", str(mapping["reason"])

    if spec and len([part for part in _MULTI_SPEC.split(spec) if part.strip()]) > 1:
        return "ambiguous", "同一药品名出现多个规格，无法判定应采用哪一个规格，拒绝自动绑定"
    context_warnings = [w for w in warnings if w.startswith("needs_context")]
    if context_warnings:
        return "ambiguous", "剂量表述依托规格/语境（needs_context），拒绝替药师换算实际量"
    if raw and re.search(r"(片|支|袋)\s*或\s*(\d+|半|一|两|三)", raw):
        return "ambiguous", "原文出现多种可能读法，拒绝按其中一种自动绑定"

    return "clear", ""


@dataclass(frozen=True)
class ConflictCandidate:
    """一条剂量冲突候选：finding + 显式人工复核标记 + 差异分级。"""

    finding: Finding
    needs_manual_review: bool
    severity_level: str
    ratio: float | None = None

    @property
    def finding_id(self) -> str:
        return self.finding.finding_id


@dataclass
class _Pair:
    """比较用的归一化配对视图（不修改任何稳定 API 结构）。"""

    entry: Any
    key: str
    generic_name: str
    org: str
    dose_value: float | None
    dose_unit: str
    dose_display: str
    freq_code: str
    freq_original: str
    source: str
    line_no: int
    raw_line: str
    drug_code: str
    drug_name: str
    spec: str
    days: str
    basis_notes: list[str]
    mapping: dict[str, object]


def _pair(entry: Any, *, drug_dict: DrugDict) -> _Pair:
    if isinstance(entry, NormalizedEntry):
        basis = entry.normalization_basis
        dose_display = (
            f"{entry.dose_value:g}{entry.dose_unit}" if entry.dose_value is not None else ""
        )
        return _Pair(
            entry=entry,
            key=normalize_ingredient(entry.generic_name),
            generic_name=entry.generic_name,
            org=entry.source_org_code,
            dose_value=entry.dose_value,
            dose_unit=entry.dose_unit,
            dose_display=dose_display,
            freq_code=entry.freq_code,
            freq_original=entry.freq_original or entry.freq_code,
            source=entry.source_ref.source,
            line_no=entry.source_ref.line_no,
            raw_line=entry.raw_excerpt,
            drug_code="",
            drug_name=entry.generic_name,
            spec="",
            days=str(entry.course_days) if entry.course_days is not None else entry.course_label,
            basis_notes=list(basis.values()),
            mapping=drug_dict.lookup(entry.generic_name),
        )

    if isinstance(entry, dict):
        entry = MedicationEntry(**{k: v for k, v in entry.items() if k in MedicationEntry.__dataclass_fields__})
    if not isinstance(entry, MedicationEntry):
        raise NormalizeError("剂量冲突算子的输入须为 NormalizedEntry / MedicationEntry / 字典")

    match = resolve_ingredient(entry)
    value: float | None = None
    unit = ""
    dose_display = f"{entry.dose_value}{entry.dose_unit}".strip()
    try:
        dose = parse_dose(entry.dose_value)
        converted = parse_unit(entry.dose_unit, value=dose.value)
        value = converted.canonical_value
        unit = converted.canonical_unit
    except NormalizeError:
        value = None
    return _Pair(
        entry=entry,
        key=normalize_ingredient(match.value) if match else "",
        generic_name=match.value if match else "",
        org=entry.source_org_code,
        dose_value=value,
        dose_unit=unit,
        dose_display=dose_display,
        freq_code=entry.freq_code.strip(),
        freq_original=entry.freq_code.strip(),
        source=entry.source_ref.file,
        line_no=entry.source_ref.line_no,
        raw_line=entry.raw_text,
        drug_code=entry.drug_code,
        drug_name=entry.drug_name,
        spec=entry.spec,
        days=entry.days,
        basis_notes=[f"适配层原文：{entry.raw_text}", f"剂量/频次字段：{dose_display} / {entry.freq_code}"],
        mapping=drug_dict.lookup(match.value if match else ""),
    )


def _evidence_for(pair: _Pair, *, field_name: str) -> EvidenceRef:
    """为一方条目构造证据引用；候选值逐个试，找不到即失败，不编造摘录。"""
    candidates: list[str] = []
    dose_original = ""
    if isinstance(pair.entry, NormalizedEntry):
        dose_original = pair.entry.dose_original
    for value in (
        pair.dose_display,
        dose_original,
        pair.freq_original,
        pair.generic_name,
        pair.drug_name,
        pair.raw_line,
    ):
        if value and value not in candidates:
            candidates.append(value)
    last_error: NormalizeError | None = None
    for value in candidates:
        try:
            return make_evidence_ref(
                source=pair.source,
                line_no=pair.line_no,
                field=field_name,
                raw_line=pair.raw_line,
                value=value,
            )
        except RxrecError as exc:
            last_error = NormalizeError(f"证据定位失败：{exc.message}")
    raise last_error or NormalizeError("证据定位失败：无任何可取原文片段")


def _finding_id(left: _Pair, right: _Pair, *, undecidable: bool = False) -> str:
    tag = "C2-U" if undecidable else "C2"
    digest = hashlib.sha256(
        "|".join(
            [
                tag,
                left.key,
                left.org,
                right.org,
                f"{left.source}:{left.line_no}",
                f"{right.source}:{right.line_no}",
            ]
        ).encode("utf-8")
    ).hexdigest()[:10]
    return f"F-C2-{digest}"


def _base_finding(left: _Pair, right: _Pair, *, severity: str, verdict: str, refs: list[EvidenceRef]) -> Finding:
    names = list(dict.fromkeys(name for name in (left.drug_name, right.drug_name, left.generic_name) if name))
    return Finding(
        finding_id=_finding_id(left, right, undecidable=verdict == "undecidable"),
        issue_type="cross_org_dose_conflict",
        severity=severity,
        basis_rule_id=C2_RULE_ID,
        basis_file=C2_BASIS_FILE,
        basis_title=C2_BASIS_TITLE,
        basis_doc=C2_BASIS_DOC,
        basis_clause=C2_BASIS_CLAUSE,
        basis_excerpt=C2_BASIS_EXCERPT,
        drug_code=left.drug_code or right.drug_code,
        drug_name=left.drug_name or right.drug_name,
        drug_names=names,
        generic_name=left.generic_name or right.generic_name,
        source_org_codes=[left.org, right.org],
        dose=f"{left.dose_display or '判不出'} ／ {right.dose_display or '判不出'}",
        freq=f"{left.freq_code or '判不出'} ／ {right.freq_code or '判不出'}",
        days=f"{left.days or '判不出'} ／ {right.days or '判不出'}",
        evidence_refs=refs,
        verdict=verdict,
    )


def _refuse_candidate(
    left: _Pair, right: _Pair, *, reason: str, severity: str = "medium"
) -> ConflictCandidate:
    """拒绝自动绑定：判不出或编码歧义仍出候选，但 verdict=undecidable。"""
    refs = [_evidence_for(left, field_name="剂量"), _evidence_for(right, field_name="剂量")]
    finding = _base_finding(left, right, severity=severity, verdict="undecidable", refs=refs)
    basis = "；".join(dict.fromkeys([*left.basis_notes[:3], *right.basis_notes[:3]]))
    finding.suggestion_draft = (
        f"机构 {left.org} 与 {right.org} 的「{finding.generic_name}」剂量冲突拒绝自动绑定：{reason}。"
        f"归一依据：{basis}。needs_manual_review=true；须药师核对两处原文后人工裁定，"
        "本条仅为候选，不构成诊断或治疗建议。"
    )
    return ConflictCandidate(finding=finding, needs_manual_review=True, severity_level=severity)


def evaluate_dose_conflict_candidates(
    entries: list[Any],
    *,
    ratio: float | None = None,
    drug_dict: DrugDict | None = None,
) -> list[ConflictCandidate]:
    """C2：同成分跨机构剂量/频次差异 → 候选清单（只报候选，不作结论）。"""
    threshold = get_dose_conflict_ratio() if ratio is None else float(ratio)
    if not 0.0 <= threshold <= 1.0:
        raise RxrecError(f"C2 阈值须在 0–1 之间：{threshold}")
    dictionary = drug_dict or load_drug_dict()
    pairs = [_pair(entry, drug_dict=dictionary) for entry in entries]

    by_key: dict[str, list[_Pair]] = {}
    for pair in pairs:
        if pair.key:
            by_key.setdefault(pair.key, []).append(pair)

    candidates: list[ConflictCandidate] = []
    for key in sorted(by_key):
        items = by_key[key]
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                left, right = items[i], items[j]
                if left.org == right.org:
                    continue

                if left.mapping["status"] == "ambiguous" or right.mapping["status"] == "ambiguous":
                    candidates.append(
                        _refuse_candidate(
                            left,
                            right,
                            reason="通用名映射到多个医保编码（同名多规格/多品种），拒绝自动绑定成分键",
                        )
                    )
                    continue
                if left.dose_value is None or right.dose_value is None:
                    candidates.append(
                        _refuse_candidate(left, right, reason="至少一处剂量判不出，禁止填默认剂量后比较")
                    )
                    continue
                if not left.freq_code or not right.freq_code:
                    candidates.append(
                        _refuse_candidate(left, right, reason="至少一处频次判不出，禁止用 UNKNOWN 兜底")
                    )
                    continue
                if left.dose_unit != right.dose_unit:
                    candidates.append(
                        _refuse_candidate(
                            left, right, reason="两侧基准单位不同（跨量纲不可换算），拒绝自动折算绑定"
                        )
                    )
                    continue

                higher = max(abs(left.dose_value), abs(right.dose_value))
                difference = abs(left.dose_value - right.dose_value)
                rel = difference / higher if higher else 0.0
                freq_equal = left.freq_code == right.freq_code
                if rel == 0.0 and freq_equal:
                    continue  # 等价写法或完全一致：不报

                severity = "high" if rel > threshold else "medium"
                source = f"{left.source}:{left.line_no}"
                target = f"{right.source}:{right.line_no}"
                if rel == 0.0:
                    describe = f"剂量等价（{left.dose_display} 与 {right.dose_display} 折算后相同），但频次不一致"
                elif rel <= threshold:
                    describe = f"剂量相对差 {rel:.1%}，在阈值 {threshold:.0%} 内"
                else:
                    describe = f"剂量相对差 {rel:.1%}，超过阈值 {threshold:.0%}"
                refs = [_evidence_for(left, field_name="剂量"), _evidence_for(right, field_name="剂量")]
                finding = _base_finding(left, right, severity=severity, verdict="flagged", refs=refs)
                basis = "；".join(dict.fromkeys([*left.basis_notes[:3], *right.basis_notes[:3]]))
                finding.suggestion_draft = (
                    f"机构 {left.org}（{source}）与 {right.org}（{target}）的"
                    f"「{finding.generic_name}」剂量/频次不一致：{describe}；"
                    f"两处原文剂量 {finding.dose}，频次 {finding.freq}。归一依据：{basis}。"
                    "needs_manual_review=true；本条为 C2 候选，须药师人工复核，"
                    "不构成诊断或治疗建议。"
                )
                candidates.append(
                    ConflictCandidate(
                        finding=finding,
                        needs_manual_review=True,
                        severity_level=severity,
                        ratio=rel,
                    )
                )

    candidates.sort(key=lambda item: (item.finding_id, item.finding.source_org_codes))
    return candidates


def evaluate_dose_conflict(entries: list[Any]) -> list[Finding]:
    """C2 兼容入口：只取候选里的 finding，不改 Finding 结构。"""
    return [candidate.finding for candidate in evaluate_dose_conflict_candidates(entries)]


__all__ = [
    "C2_RULE_ID",
    "C2_BASIS_FILE",
    "C2_BASIS_TITLE",
    "C2_BASIS_DOC",
    "C2_BASIS_CLAUSE",
    "C2_BASIS_EXCERPT",
    "DOSE_CONFLICT_RATIO_ENV",
    "DEFAULT_DOSE_CONFLICT_RATIO",
    "get_dose_conflict_ratio",
    "detect_ambiguity",
    "ConflictCandidate",
    "evaluate_dose_conflict_candidates",
    "evaluate_dose_conflict",
]
