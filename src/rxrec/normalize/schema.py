"""归一后结构与校验 schema（核心差异化模块 B 第一段）。

外院处方里「每次半片 qd 半月」这类自由表述，必须先归一成结构化条目，
才允许参与任何判定。本模块只定义**归一后的结构、校验与失败语义**：

* ``NormalizedEntry`` —— 归一后的结构化条目，逐字段带来源与置信度标记；
* ``validate`` / ``require_valid`` —— 非法组合即失败（绝不填默认剂量/频次）；
* ``NormalizeFailure`` —— 表述判不出时的显式失败记录，原始表述与行级锚点齐全；
* ``normalize_entry`` —— 把适配层 ``MedicationEntry`` 归一，成功返回条目，失败返回失败记录。

硬约束：判不出即失败；不产生 ``dose_value=0``、``freq_code=UNKNOWN`` 之类的默认值；
失败原因只写「为什么判不出」，不回显患者可识别信息。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from rxrec.adapters.base import MedicationEntry
from rxrec.engine.errors import RxrecError
from rxrec.rules.engine import DOSAGE_FORM_SUFFIXES, resolve_ingredient

#: 置信度来源三类分开标记，供对照实验分层统计
DETERMINISTIC = "确定性"
MODEL = "模型"
HYBRID = "混合"
CONFIDENCE_SOURCES: tuple[str, ...] = (DETERMINISTIC, MODEL, HYBRID)

#: 已支持的内部频次码（判不出必须失败，禁止 UNKNOWN 兜底）
KNOWN_FREQ_CODES: tuple[str, ...] = (
    "qd",
    "bid",
    "tid",
    "qid",
    "qn",
    "qod",
    "q8h",
    "q6h",
    "q12h",
    "prn",
)

#: 疗程语义标签：有限疗程 / 单次给药（出院带药，out_of_scope 候选）/ 长期 / 判不出
COURSE_FINITE = "finite"
COURSE_SINGLE = "out_of_scope"
COURSE_INDEFINITE = "indefinite"


class NormalizeError(RxrecError):
    """表述判不出即失败；失败时绝不返回默认剂量或默认频次。"""

    def __init__(self, reason: str, *, hint: str = "") -> None:
        super().__init__(f"归一失败：{reason}", hint=hint)
        self.reason = reason


class NeedsContextError(NormalizeError):
    """数值可解析但依赖规格/语境才能确定实际量（如「半片」需知道单片规格）。"""


class NormalizeSchemaError(NormalizeError):
    """归一后结构非法（字段自相矛盾或缺失）。"""


@dataclass(frozen=True)
class NormalizedSourceRef:
    """归一条目的行级锚点：来源文件 + 物理行号。

    与适配层 ``SourceRef(file, line_no)`` 一一对应：``source`` 即来源文件。
    额外保留 ``file`` 只读别名，便于与稳定 API 混用。
    """

    source: str
    line_no: int

    @property
    def file(self) -> str:
        return self.source

    def as_dict(self) -> dict[str, object]:
        return {"source": self.source, "line_no": self.line_no}


def make_source_ref(source: str, line_no: int) -> NormalizedSourceRef:
    """构造行级锚点；来源为空或行号非正即失败。"""
    if not str(source).strip():
        raise NormalizeSchemaError("行级锚点缺来源文件")
    if not isinstance(line_no, int) or line_no <= 0:
        raise NormalizeSchemaError("行级锚点缺有效物理行号")
    return NormalizedSourceRef(source=str(source), line_no=line_no)


@dataclass
class NormalizedEntry:
    """一条归一后的用药条目。

    ``dose_value`` 为换算到基准单位后的数值，``dose_unit`` 为基准单位；
    判不出时两者都不填（None / 空串），并以 ``NormalizeFailure`` 记录失败。
    """

    generic_name: str
    raw_excerpt: str
    source_ref: NormalizedSourceRef
    confidence_source: str = DETERMINISTIC
    form: str = ""
    dose_value: float | None = None
    dose_unit: str = ""
    dose_original: str = ""
    freq_code: str = ""
    freq_original: str = ""
    course_days: float | None = None
    course_label: str = ""
    course_original: str = ""
    route: str = ""
    source_org_code: str = ""
    source_type: str = ""
    #: 归一依据（每字段的解析依据串），供冲突候选回指
    normalization_basis: dict[str, str] = field(default_factory=dict)
    #: 解析告警（如 needs_context），不改变字段值但提示人工复核
    parse_warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "generic_name": self.generic_name,
            "form": self.form,
            "dose_value": self.dose_value,
            "dose_unit": self.dose_unit,
            "dose_original": self.dose_original,
            "freq_code": self.freq_code,
            "freq_original": self.freq_original,
            "course_days": self.course_days,
            "course_label": self.course_label,
            "course_original": self.course_original,
            "route": self.route,
            "source_org_code": self.source_org_code,
            "source_type": self.source_type,
            "source_ref": self.source_ref.as_dict(),
            "raw_excerpt": self.raw_excerpt,
            "confidence_source": self.confidence_source,
            "normalization_basis": dict(self.normalization_basis),
            "parse_warnings": list(self.parse_warnings),
        }


def validate(entry: NormalizedEntry) -> list[str]:
    """校验归一后条目；返回错误清单（空清单表示合法）。"""
    errors: list[str] = []
    if not str(entry.generic_name).strip():
        errors.append("通用名为空：无法建立成分键，应产出 NormalizeFailure")
    if entry.confidence_source not in CONFIDENCE_SOURCES:
        errors.append(f"置信度来源 {entry.confidence_source!r} 不在取值域（确定性/模型/混合）")
    if not str(entry.raw_excerpt).strip():
        errors.append("原文片段为空：归一条目必须能指回原始表述")
    if not str(entry.source_ref.source).strip() or entry.source_ref.line_no <= 0:
        errors.append("行级锚点不完整：缺来源文件或有效行号")
    if entry.dose_value is None:
        if str(entry.dose_unit).strip():
            errors.append("剂量单位有值但剂量值为空：禁止只填一半")
    else:
        if entry.dose_value <= 0:
            errors.append(f"剂量值 {entry.dose_value} 非正数：禁止用 0 兜底")
        if not str(entry.dose_unit).strip():
            errors.append("剂量值有值但剂量单位为空")
    if not entry.freq_code:
        errors.append("频次判不出：不得留空或填 UNKNOWN，应产出 NormalizeFailure")
    elif entry.freq_code not in KNOWN_FREQ_CODES:
        errors.append(f"频次码 {entry.freq_code!r} 不在已知取值域")
    if entry.course_days is not None and entry.course_days <= 0:
        errors.append(f"疗程天数 {entry.course_days} 非正数")
    if entry.course_days is None and not entry.course_label:
        errors.append("疗程天数缺失且无语义标签（单次须标 out_of_scope）")
    return errors


def require_valid(entry: NormalizedEntry) -> None:
    """校验失败即抛错；只写字段名与原因，不回显原文载荷。"""
    errors = validate(entry)
    if errors:
        raise NormalizeSchemaError("；".join(errors))


@dataclass(frozen=True)
class NormalizeFailure:
    """归一失败的显式记录：判不出必须有因、有原文、有行级锚点。"""

    reason: str
    raw: str
    source_ref: NormalizedSourceRef
    field: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "reason": self.reason,
            "raw": self.raw,
            "source_ref": self.source_ref.as_dict(),
            "field": self.field,
        }


@dataclass
class NormalizeResult:
    """一批材料的归一结果：成功条目与失败记录分开，绝不互相冒充。"""

    entries: list[NormalizedEntry] = field(default_factory=list)
    failures: list[NormalizeFailure] = field(default_factory=list)

    def add_entry(self, entry: NormalizedEntry) -> None:
        require_valid(entry)
        self.entries.append(entry)

    def add_failure(self, failure: NormalizeFailure) -> None:
        if not failure.reason or not failure.raw:
            raise NormalizeSchemaError("失败记录缺原因或原始表述")
        self.failures.append(failure)

    @property
    def counts(self) -> dict[str, int]:
        return {"success": len(self.entries), "failed": len(self.failures)}


def _entry_from_dict(payload: dict[str, Any]) -> MedicationEntry:
    """把字典形态的输入还原成适配层条目（缺字段留空，由校验负责失败）。"""
    allowed = {name for name in MedicationEntry.__dataclass_fields__}
    values = {key: value for key, value in payload.items() if key in allowed}
    ref = payload.get("source_ref") or {}
    if isinstance(ref, dict):
        values["source_ref"] = type(MedicationEntry.__dataclass_fields__["source_ref"].default_factory)(
            file=str(ref.get("file") or ref.get("source") or ""),
            line_no=int(ref.get("line_no") or 0),
        )
    return MedicationEntry(**values)


def _as_medication_entry(entry: Any) -> MedicationEntry:
    if isinstance(entry, MedicationEntry):
        return entry
    if isinstance(entry, dict):
        return _entry_from_dict(entry)
    raise NormalizeSchemaError("归一输入须为 MedicationEntry 或字典形态条目")


def _form_of(entry: MedicationEntry) -> str:
    name = entry.drug_name or entry.drug_code
    for suffix in DOSAGE_FORM_SUFFIXES:
        if name.endswith(suffix):
            return suffix
    return ""


def normalize_entry(
    entry: Any,
    *,
    confidence_source: str = DETERMINISTIC,
) -> NormalizedEntry | NormalizeFailure:
    """把一条适配层条目归一；判不出返回 ``NormalizeFailure``，绝不填默认值。

    优先取结构化字段；结构化字段缺失时从原文片段里抽取。抽取仍判不出的，
    返回显式失败记录（附原因、原文与行号），不产出带 0 或 UNKNOWN 的条目。
    """
    from rxrec.normalize.expressions import (
        NormalizeError as ExpressionError,
    )
    from rxrec.normalize.expressions import (
        parse_course,
        parse_dose,
        parse_frequency,
        parse_unit,
        parse_free_text,
    )

    med = _as_medication_entry(entry)
    raw = med.raw_text.strip()
    source_value = med.source_ref.file
    if hasattr(med.source_ref, "source"):  # 兼容归一层自带的锚点
        source_value = source_value or getattr(med.source_ref, "source", "")
    line_no = med.source_ref.line_no

    def fail(reason: str, field_name: str = "") -> NormalizeFailure:
        try:
            ref = make_source_ref(source_value, line_no)
        except NormalizeSchemaError:
            ref = NormalizedSourceRef(source=str(source_value), line_no=line_no)
        return NormalizeFailure(reason=reason, raw=raw, source_ref=ref, field=field_name)

    if not raw:
        return fail("原文片段为空，无法建立证据回指", "raw_excerpt")
    if not source_value or line_no <= 0:
        return fail("缺来源文件或物理行号，无法建立行级锚点", "source_ref")

    match = resolve_ingredient(med)
    if match is None:
        return fail("通用名与药品名称均缺失，无法解析成分键", "generic_name")

    free = parse_free_text(raw)

    # 剂量：结构化值优先，缺失时退回原文抽取
    dose_text = med.dose_value.strip() or free.get("dose", "")
    if not dose_text:
        return fail("剂量表述缺失，判不出具体数值", "dose_value")
    try:
        dose = parse_dose(dose_text)
    except ExpressionError as exc:
        return fail(f"剂量判不出：{exc.reason}", "dose_value")

    unit_text = med.dose_unit.strip() or free.get("unit", "")
    if not unit_text:
        return fail("剂量单位缺失，无法折算基准单位（不填默认单位）", "dose_unit")
    try:
        unit = parse_unit(unit_text, value=dose.value)
    except ExpressionError as exc:
        return fail(f"剂量单位判不出：{exc.reason}", "dose_unit")
    if unit.dimension != "count" and dose.needs_context:
        return fail(
            "剂量依托语境（如半片需结合单片规格）且单位非计数单位，拒绝猜测",
            "dose_value",
        )

    freq_text = med.freq_code.strip() or free.get("freq", "")
    if not freq_text:
        return fail("频次表述缺失，判不出（禁止 UNKNOWN 兜底）", "freq_code")
    try:
        freq = parse_frequency(freq_text)
    except ExpressionError as exc:
        return fail(f"频次判不出：{exc.reason}", "freq_code")

    course_text = med.days.strip() or free.get("course", "")
    if not course_text:
        return fail("疗程表述缺失，判不出天数", "course_days")
    try:
        course = parse_course(course_text)
    except ExpressionError as exc:
        return fail(f"疗程判不出：{exc.reason}", "course_days")

    warnings: list[str] = []
    if dose.needs_context:
        warnings.append(f"needs_context:{dose.basis}")

    entry = NormalizedEntry(
        generic_name=match.value,
        raw_excerpt=raw,
        source_ref=make_source_ref(source_value, line_no),
        confidence_source=confidence_source,
        form=_form_of(med),
        dose_value=unit.canonical_value,
        dose_unit=unit.canonical_unit,
        dose_original=dose.original,
        freq_code=freq.code,
        freq_original=freq.original,
        course_days=course.days,
        course_label=course.label,
        course_original=course.original,
        route=med.route.strip(),
        source_org_code=med.source_org_code.strip(),
        source_type=med.source_type.strip(),
        normalization_basis={
            "generic_name": f"{match.field}：{match.value}",
            "dose_value": dose.basis,
            "dose_unit": unit.basis,
            "freq_code": freq.basis,
            "course_days": course.basis,
        },
        parse_warnings=warnings,
    )
    try:
        require_valid(entry)
    except NormalizeSchemaError as exc:
        return fail(f"归一后结构校验失败：{exc.reason}", "schema")
    return entry


__all__ = [
    "DETERMINISTIC",
    "MODEL",
    "HYBRID",
    "CONFIDENCE_SOURCES",
    "KNOWN_FREQ_CODES",
    "COURSE_FINITE",
    "COURSE_SINGLE",
    "COURSE_INDEFINITE",
    "NormalizeError",
    "NeedsContextError",
    "NormalizeSchemaError",
    "NormalizedSourceRef",
    "make_source_ref",
    "NormalizedEntry",
    "validate",
    "require_valid",
    "NormalizeFailure",
    "NormalizeResult",
    "normalize_entry",
]
