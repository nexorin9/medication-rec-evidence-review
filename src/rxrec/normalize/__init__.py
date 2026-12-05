"""表述归一（核心差异化模块 B）：自由文本 → 结构化条目 → 歧义拒绝 → 对照回归。

五段分工：

* ``schema`` —— 归一后结构、校验 schema 与显式失败记录；
* ``expressions`` —— 剂量/单位/频次/疗程口语解析（判不出即失败）；
* ``drug_dict`` —— 通用名→医保编码外置可更新字典（23 位结构校验）；
* ``ambiguity`` —— 歧义拒绝与跨机构剂量冲突候选算子（C2）；
* ``regression`` —— 归一独立评测与可复算的规则-only 基线对照。
"""

from rxrec.normalize.expressions import (
    parse_course,
    parse_dose,
    parse_frequency,
    parse_free_text,
    parse_unit,
)
from rxrec.normalize.schema import (
    CONFIDENCE_SOURCES,
    DETERMINISTIC,
    HYBRID,
    MODEL,
    NormalizeError,
    NormalizeFailure,
    NormalizeResult,
    NormalizedEntry,
    NormalizedSourceRef,
    normalize_entry,
    validate,
)

__all__ = [
    "DETERMINISTIC",
    "MODEL",
    "HYBRID",
    "CONFIDENCE_SOURCES",
    "NormalizeError",
    "NormalizedSourceRef",
    "NormalizedEntry",
    "NormalizeFailure",
    "NormalizeResult",
    "normalize_entry",
    "validate",
    "parse_dose",
    "parse_unit",
    "parse_frequency",
    "parse_course",
    "parse_free_text",
]
