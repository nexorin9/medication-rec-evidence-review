"""统一内部结构与取数适配层契约。

本模块定义三路取数（区域平台调阅 / 本院 HIS 只读视图 / 外院处方文件投递）
必须共同产出的内部结构 `MedicationEntry`，以及适配层的返回结构与告警分级。

契约四要素（三路一致）：

1. **来源标识** `source_org_code` —— 用药来自哪一家机构；
2. **来源类型** `source_type` —— 走的哪一路取数形态；
3. **原始文本** `raw_text` —— 该行原文，逐字保留，不改写、不截断；
4. **行号锚点** `source_ref.line_no` —— 物理行号（三路口径一致，见 spec.md §8）。

解析告警分级（spec.md §3）：

* ``info``    —— 行已归属，只是有可查的加工痕迹（合并单元格回填、字段截断）；
* ``warning`` —— 该行被判定为非用药行（空行、分页分隔、重复表头），有归属记录；
* ``error``   —— 该行不可用，**必须让适配器显式失败**，不得静默丢行。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum

from rxrec.engine.errors import EvidenceMismatchError, ParseError

#: 结构化字段的最大长度；超长保留首尾并标 truncated（原文 raw_text 不受影响）
MAX_FIELD_LEN = 64
#: 字段截断标记；证据摘录定位时按首段定位（保证摘录仍是原文行的连续子串）
TRUNCATION_MARK = "…（已截断）"


@dataclass(frozen=True)
class SourceRef:
    """行号级锚点：文件名 + 物理行号。"""

    file: str
    line_no: int

    def as_dict(self) -> dict[str, object]:
        return {"file": self.file, "line_no": self.line_no}


@dataclass
class MedicationEntry:
    """一条用药条目（三路 adapter 逐字段相等的统一内部结构）。"""

    drug_code: str = ""
    drug_name: str = ""
    generic_name: str = ""
    spec: str = ""
    strength: str = ""
    dose_value: str = ""
    dose_unit: str = ""
    freq_code: str = ""
    route: str = ""
    start_date: str = ""
    days: str = ""
    source_org_code: str = ""
    source_type: str = ""
    raw_text: str = ""
    source_ref: SourceRef = field(default_factory=lambda: SourceRef(file="", line_no=0))

    def as_dict(self) -> dict[str, object]:
        return {
            "drug_code": self.drug_code,
            "drug_name": self.drug_name,
            "generic_name": self.generic_name,
            "spec": self.spec,
            "strength": self.strength,
            "dose_value": self.dose_value,
            "dose_unit": self.dose_unit,
            "freq_code": self.freq_code,
            "route": self.route,
            "start_date": self.start_date,
            "days": self.days,
            "source_org_code": self.source_org_code,
            "source_type": self.source_type,
            "raw_text": self.raw_text,
            "source_ref": self.source_ref.as_dict(),
        }


class ParseLevel(str, Enum):
    """解析告警分级。"""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True)
class ParseWarning:
    """一条可查的解析告警。"""

    level: ParseLevel
    source: str
    code: str
    message: str
    line_no: int | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "level": self.level.value,
            "source": self.source,
            "code": self.code,
            "message": self.message,
            "line_no": self.line_no,
        }


@dataclass
class SourceSummary:
    """一路取数的结果摘要（进导出包 manifest 与 CLI 摘要）。"""

    source: str
    source_org_code: str
    source_org_name: str
    source_type: str
    #: 取数通道代号（file_drop / regional_http / his_view）——「从哪条路取到的」
    route: str = ""
    physical_rows: int = 0
    parsed_rows: int = 0
    noise_rows: int = 0
    usable: bool = True
    note: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "source": self.source,
            "source_org_code": self.source_org_code,
            "source_org_name": self.source_org_name,
            "source_type": self.source_type,
            "route": self.route,
            "physical_rows": self.physical_rows,
            "parsed_rows": self.parsed_rows,
            "noise_rows": self.noise_rows,
            "usable": self.usable,
            "note": self.note,
        }


class SourceIndex:
    """按来源文件保存物理行的原文，供证据链回指。

    证据摘录必须是原文行的子串，因此判定内核需要能随时取回「某文件第 N 行的原文」。
    """

    def __init__(self) -> None:
        self._lines: dict[str, dict[int, str]] = {}

    def add(self, source: str, line_no: int, text: str) -> None:
        self._lines.setdefault(source, {})[line_no] = text

    def raw_line(self, source: str, line_no: int) -> str:
        try:
            return self._lines[source][line_no]
        except KeyError as exc:  # pragma: no cover - 由调用方保证不越界
            raise EvidenceMismatchError(
                "证据定位失败：原文行不在索引中",
                source=source,
                line_no=line_no,
                hint="该行可能来自合并单元格回填，需按字段来源行定位",
            ) from exc

    def has(self, source: str, line_no: int) -> bool:
        return line_no in self._lines.get(source, {})

    @property
    def sources(self) -> list[str]:
        return sorted(self._lines)

    def items(self) -> list[tuple[str, int, str]]:
        """全部原文行（来源文件, 物理行号, 原文），供留底与证据索引使用。"""
        return [
            (source, line_no, text)
            for source in sorted(self._lines)
            for line_no, text in sorted(self._lines[source].items())
        ]


@dataclass
class BatchParseResult:
    """一批材料的取数结果。"""

    entries: list[MedicationEntry] = field(default_factory=list)
    warnings: list[ParseWarning] = field(default_factory=list)
    sources: list[SourceSummary] = field(default_factory=list)
    index: SourceIndex = field(default_factory=SourceIndex)
    #: 批次内条目序号 → 字段名 → 该字段值实际所在的物理行号（合并单元格回填时与条目行不同）
    entry_field_origins: dict[int, dict[str, int]] = field(default_factory=dict)
    #: 响应/文件里出现但统一结构不认识的字段名（字段改名或新增时留痕，不静默丢字段）
    #: 仅追加，不改动既有字段的签名与顺序。
    unmapped_fields: list[str] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        return all(src.usable for src in self.sources)

    def errors(self) -> list[ParseWarning]:
        return [w for w in self.warnings if w.level is ParseLevel.ERROR]

    def origin_line(self, entry_index: int, field_name: str, default: int) -> int:
        """取某条目某字段实际所在的物理行号。"""
        return self.entry_field_origins.get(entry_index, {}).get(field_name, default)


#: 契约四要素的字段名（三路共用；取数产物缺一即判契约不成立）
CONTRACT_ELEMENTS: tuple[str, ...] = ("source_org_code", "source_type", "raw_text", "source_ref")


class AdapterContract(ABC):
    """三路取数适配器的统一契约：``fetch`` 之后必须交出同一结构。

    契约只约束返回类型，不约束各路 ``fetch`` 的入参形态（区域平台要患者号，
    文件投递与 HIS 视图不需要）。三路实现各自继承本类以表明遵守契约。
    """

    @abstractmethod
    def fetch(self) -> BatchParseResult:
        """取数并返回统一结构；失败按各路约定显式处理，绝不静默丢行。"""
        raise TypeError("AdapterContract.fetch 必须由子类实现")


def validate_entry(entry: MedicationEntry) -> list[str]:
    """校验单条条目的契约四要素，返回问题列表（空列表表示通过）。

    四要素缺一，证据链就断了：没有来源标识无法跨机构比对，没有来源类型无法
    区分口径，没有原始文本无法回指，没有非负行号锚点无法定位。
    """
    problems: list[str] = []
    if not str(entry.source_org_code).strip():
        problems.append("source_org_code（来源标识）缺失")
    if not str(entry.source_type).strip():
        problems.append("source_type（来源类型）缺失")
    if not str(entry.raw_text).strip():
        problems.append("raw_text（原始文本）缺失")
    if entry.source_ref.line_no < 0:
        problems.append(f"source_ref.line_no（行号锚点）为负数：{entry.source_ref.line_no}")
    return problems


def validate_result(result: BatchParseResult) -> list[str]:
    """校验一批取数产物的全部条目，问题带上条目序号。"""
    problems: list[str] = []
    for index, entry in enumerate(result.entries):
        for problem in validate_entry(entry):
            problems.append(f"条目 {index}：{problem}")
    return problems


def has_error(result: BatchParseResult) -> bool:
    """该批取数是否含 error 级告警。"""
    return bool(result.errors())


def fail_on_errors(result: BatchParseResult) -> None:
    """error 级告警必须显式失败，不得静默丢行。

    告警消息里只带来源、行号与错误码（可操作信息），不带原始载荷。
    """
    errors = result.errors()
    if not errors:
        return
    details: list[str] = []
    for warning in errors:
        where = ""
        if warning.source:
            where = warning.source
            if warning.line_no is not None:
                where += f" 第 {warning.line_no} 行"
        details.append(f"{warning.code}（{where}）" if where else warning.code)
    raise ParseError(
        "取数存在 error 级告警，已中止以免静默丢行：" + "、".join(details),
        hint="请修正输入后重跑；带 error 告警的行不得被当作无问题跳过",
    )


@dataclass(frozen=True)
class UnmappedCounts:
    """实体绑定三键与通用名映射的缺口计数（供映射与归一化环节核对）。"""

    total_entries: int = 0
    #: 缺医保编码 drug_code 的条目数
    drug_code_missing: int = 0
    #: 缺患者假名 patient_ref 的条目数（批次级参数未传入则全部计入）
    patient_ref_missing: int = 0
    #: 缺来源机构 source_org_code 的条目数
    source_org_code_missing: int = 0
    #: 三键任一缺失的条目数（去重后）
    binding_incomplete: int = 0
    #: 有通用名但未映射到医保编码的条目数
    generic_unmapped: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "total_entries": self.total_entries,
            "drug_code_missing": self.drug_code_missing,
            "patient_ref_missing": self.patient_ref_missing,
            "source_org_code_missing": self.source_org_code_missing,
            "binding_incomplete": self.binding_incomplete,
            "generic_unmapped": self.generic_unmapped,
        }


def unmapped_counts(
    result: BatchParseResult,
    *,
    patient_ref: str = "",
    generic_to_code: Callable[[str], str] | None = None,
) -> UnmappedCounts:
    """统计两类未映射：实体绑定三键缺失、通用名→医保编码未映射。

    ``generic_to_code`` 由归一化的药品字典提供（如 drug_dict 的查询函数）。
    只统计「有通用名、但注入字典查不到」的条目；通用名为空不计入未映射。
    未传映射函数时无从判断命中，generic_unmapped 记 0（三键缺口仍照常计）。
    """
    counts = UnmappedCounts(total_entries=len(result.entries))
    drug_code_missing = 0
    patient_ref_missing = 0
    org_missing = 0
    binding_incomplete = 0
    generic_unmapped = 0
    for entry in result.entries:
        missing_drug = not entry.drug_code.strip()
        missing_patient = not patient_ref.strip()
        missing_org = not entry.source_org_code.strip()
        drug_code_missing += int(missing_drug)
        patient_ref_missing += int(missing_patient)
        org_missing += int(missing_org)
        binding_incomplete += int(missing_drug or missing_patient or missing_org)
        if generic_to_code is not None and entry.generic_name.strip():
            if not generic_to_code(entry.generic_name).strip():
                generic_unmapped += 1
    return UnmappedCounts(
        total_entries=counts.total_entries,
        drug_code_missing=drug_code_missing,
        patient_ref_missing=patient_ref_missing,
        source_org_code_missing=org_missing,
        binding_incomplete=binding_incomplete,
        generic_unmapped=generic_unmapped,
    )


__all__ = [
    "MAX_FIELD_LEN",
    "TRUNCATION_MARK",
    "CONTRACT_ELEMENTS",
    "AdapterContract",
    "validate_entry",
    "validate_result",
    "has_error",
    "fail_on_errors",
    "UnmappedCounts",
    "unmapped_counts",
    "SourceRef",
    "MedicationEntry",
    "ParseLevel",
    "ParseWarning",
    "SourceSummary",
    "SourceIndex",
    "BatchParseResult",
]
