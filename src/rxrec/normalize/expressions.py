"""剂量 / 单位 / 频次 / 疗程的口语解析（判不出即失败，不填默认值）。

解析口径：

* 分数剂量（半片 / 一片半 / 三分之一）与中文数字解析成数值；依托规格的片剂分数
  标 ``needs_context=True``，不替药师换算成毫克；
* 单位折算到基准单位（质量统一到 mg，体积 ml、国际单位 IU、计数单位各留本维），
  **保留原值与原写法**（0.5g 与 500mg 折算后同为 500mg）；
* 频次别名映射内部 freq_code 并保留原表述；隔日、prn 各自独立，不合并；
* 判不出一律抛 ``NormalizeError``（含子类 ``NeedsContextError``），
  禁止 ``dose_value=0`` / ``freq_code=UNKNOWN`` 之类兜底。

错误信息只写解析口径，不回显原始载荷，避免患者信息进入日志。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from rxrec.normalize.schema import (
    COURSE_FINITE,
    COURSE_INDEFINITE,
    COURSE_SINGLE,
    NeedsContextError,
    NormalizeError,
)

# 重新导出，便于调用方统一从 expressions 引入异常类型
__all__ = [
    "NormalizeError",
    "NeedsContextError",
    "DoseValue",
    "UnitValue",
    "FrequencyValue",
    "CourseValue",
    "parse_dose",
    "parse_unit",
    "parse_frequency",
    "parse_course",
    "parse_free_text",
    "FREQUENCY_ALIASES",
]

_CN_DIGITS: dict[str, int] = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}

#: 单位表：(量纲, 基准单位, 换算系数)。质量统一到 mg；跨量纲不可换算，拒绝猜测。
_UNIT_TABLE: dict[str, tuple[str, str, float]] = {
    "mg": ("mass", "mg", 1.0),
    "毫克": ("mass", "mg", 1.0),
    "g": ("mass", "mg", 1000.0),
    "克": ("mass", "mg", 1000.0),
    "ug": ("mass", "mg", 0.001),
    "μg": ("mass", "mg", 0.001),
    "微克": ("mass", "mg", 0.001),
    "ml": ("volume", "ml", 1.0),
    "毫升": ("volume", "ml", 1.0),
    "iu": ("iu", "IU", 1.0),
    "国际单位": ("iu", "IU", 1.0),
    "片": ("count", "片", 1.0),
    "支": ("count", "支", 1.0),
    "袋": ("count", "袋", 1.0),
}

#: 频次别名 → (freq_code, 间隔小时数)。prn 无固定间隔。
FREQUENCY_ALIASES: dict[str, tuple[str, float | None]] = {
    "qd": ("qd", 24.0),
    "每日一次": ("qd", 24.0),
    "每日1次": ("qd", 24.0),
    "一天一次": ("qd", 24.0),
    "一日一次": ("qd", 24.0),
    "bid": ("bid", 12.0),
    "每日两次": ("bid", 12.0),
    "每日二次": ("bid", 12.0),
    "每日2次": ("bid", 12.0),
    "一天两次": ("bid", 12.0),
    "一日两次": ("bid", 12.0),
    "tid": ("tid", 8.0),
    "每日三次": ("tid", 8.0),
    "每日3次": ("tid", 8.0),
    "一天三次": ("tid", 8.0),
    "qid": ("qid", 6.0),
    "每日四次": ("qid", 6.0),
    "每日4次": ("qid", 6.0),
    "qn": ("qn", 24.0),
    "每晚一次": ("qn", 24.0),
    "每晚1次": ("qn", 24.0),
    "qod": ("qod", 48.0),
    "隔日一次": ("qod", 48.0),
    "隔日1次": ("qod", 48.0),
    "隔天一次": ("qod", 48.0),
    "每隔日一次": ("qod", 48.0),
    "q8h": ("q8h", 8.0),
    "每8小时一次": ("q8h", 8.0),
    "每8小时": ("q8h", 8.0),
    "8小时一次": ("q8h", 8.0),
    "q6h": ("q6h", 6.0),
    "每6小时一次": ("q6h", 6.0),
    "每6小时": ("q6h", 6.0),
    "6小时一次": ("q6h", 6.0),
    "q12h": ("q12h", 12.0),
    "每12小时一次": ("q12h", 12.0),
    "每12小时": ("q12h", 12.0),
    "prn": ("prn", None),
    "必要时": ("prn", None),
    "按需": ("prn", None),
    "必要时使用": ("prn", None),
}

#: 疗程别名（字面量）；数值型疗程（N日 / N天 / N周）另走正则
_COURSE_ALIASES: tuple[str, ...] = (
    "单次",
    "单剂",
    "一次给药",
    "出院带药单次",
    "半月",
    "半个月",
    "一周",
    "一星期",
    "一个月",
    "一月",
    "长期",
    "长期服用",
    "持续用药",
)

_DOSE_PREFIX = re.compile(r"^(?:每次|每回|单次|一次|剂量|服|取)\s*")
_ASCII_NUMBER = re.compile(r"^(\d+(?:\.\d+)?)")


def _cn_number(text: str) -> float | None:
    """解析中文整数（支持到「二十一」这类两位组合）。"""
    text = text.strip()
    if not text:
        return None
    if text in _CN_DIGITS:
        return float(_CN_DIGITS[text])
    if "十" in text:
        left, _, right = text.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        return float(tens * 10 + ones)
    total = 0
    for char in text:
        if char not in _CN_DIGITS:
            return None
        total = total * 10 + _CN_DIGITS[char]
    return float(total)


def _number(text: str) -> float | None:
    """解析阿拉伯数字或中文数字；判不出返回 None。"""
    text = unicodedata.normalize("NFKC", text).strip()
    matched = _ASCII_NUMBER.match(text)
    if matched:
        return float(matched.group(1))
    return _cn_number(text)


@dataclass(frozen=True)
class DoseValue:
    """一次剂量解析结果。"""

    value: float
    original: str
    unit_hint: str = ""
    needs_context: bool = False
    basis: str = ""


def parse_dose(text: str) -> DoseValue:
    """解析剂量数值：整数 / 小数 / 分数 / 中文数字 / 片剂分数。

    「半片」「一片半」这类依托单片规格的数值标 ``needs_context=True``，
    不擅自换算成质量单位；「适量」「遵医嘱」等一律判失败。
    """
    original = str(text).strip()
    if not original:
        raise NormalizeError("剂量表述为空，无法解析为确定数值")
    normalized = unicodedata.normalize("NFKC", original)
    stripped = _DOSE_PREFIX.sub("", normalized).strip()
    if not stripped:
        raise NormalizeError("剂量表述仅含语境词，无法解析为确定数值")

    # 分数读法：三分之一 / 四分之一 / 三分之二
    fraction = re.match(r"^([一二两三四五六七八九十]+)分之([一二两三四五六七八九十]+)(片|支|袋)?$", stripped)
    if fraction:
        denominator = _cn_number(fraction.group(1))
        numerator = _cn_number(fraction.group(2))
        if denominator is None or numerator is None or denominator == 0:
            raise NormalizeError("分数剂量分母或分子无效")
        value = numerator / denominator
        hint = fraction.group(3) or ""
        return DoseValue(
            value=value,
            original=original,
            unit_hint=hint,
            needs_context=bool(hint),
            basis=f"分数读法：{fraction.group(1)}分之{fraction.group(2)}={value:g}",
        )

    # 「一片半」「半片」「两片半」：X片半 = X+0.5；半片 = 0.5
    tablet = re.match(r"^([一二两三四五六七八九十半]+)片(半)?$", stripped)
    if tablet:
        head = tablet.group(1)
        base = 0.5 if head == "半" else _cn_number(head)
        if base is None:
            raise NormalizeError("片剂剂量中文数字无效")
        value = base + (0.5 if tablet.group(2) else 0.0)
        return DoseValue(
            value=value,
            original=original,
            unit_hint="片",
            needs_context=True,
            basis=f"片剂分数读法：{head}片{'半' if tablet.group(2) else ''}={value:g}片（需结合单片规格）",
        )

    # 阿拉伯数字（可带单位后缀）：0.5mg / 500mg / 3
    decimal = re.match(r"^(\d+(?:\.\d+)?)\s*(mg|ug|μg|g|ml|IU|片|支|袋|毫克|微克|毫升|国际单位)?$", stripped, re.IGNORECASE)
    if decimal:
        value = float(decimal.group(1))
        if value <= 0:
            raise NormalizeError("剂量数值非正数：禁止用 0 兜底")
        return DoseValue(
            value=value,
            original=original,
            unit_hint=(decimal.group(2) or ""),
            needs_context=False,
            basis=f"阿拉伯数字：{decimal.group(1)}",
        )

    # 单字「半」：等价于 0.5，依托单位才知实际量
    if stripped == "半":
        return DoseValue(
            value=0.5,
            original=original,
            unit_hint="",
            needs_context=True,
            basis="分数读法：半=0.5（需结合单位与规格）",
        )

    # 裸中文数字：三 / 十 / 十二
    cn = _cn_number(stripped)
    if cn is not None and cn > 0:
        return DoseValue(
            value=cn,
            original=original,
            unit_hint="",
            needs_context=False,
            basis=f"中文数字：{stripped}={cn:g}",
        )

    raise NormalizeError("剂量表述既非整数/小数，也非已知分数或中文数字")


@dataclass(frozen=True)
class UnitValue:
    """单位解析与折算结果：保留原值与原写法，同时给出基准值。"""

    raw: str
    original_value: float | None
    canonical_value: float | None
    canonical_unit: str
    dimension: str
    factor: float
    basis: str


def parse_unit(text: str, value: float | None = None) -> UnitValue:
    """解析剂量单位并折算基准单位；跨量纲不可换算，判不出抛失败。

    ``text`` 可只写单位（"g"），也可带数值（"0.5g"）；``value`` 显式给定时以其为准。
    """
    original = str(text).strip()
    if not original:
        raise NormalizeError("剂量单位为空，无法折算基准单位")
    normalized = unicodedata.normalize("NFKC", original).replace("μ", "u").replace("µ", "u")

    token = ""
    for candidate in sorted(_UNIT_TABLE, key=len, reverse=True):
        if normalized.lower().endswith(candidate.lower()):
            token = candidate
            break
    if not token:
        raise NormalizeError("剂量单位不在受支持集合（mg/g/ug/ml/IU/片/支/袋）内")

    dimension, canonical_unit, factor = _UNIT_TABLE[token]
    if value is None:
        matched = _ASCII_NUMBER.match(normalized)
        value = float(matched.group(1)) if matched else None
    original_value = value
    canonical_value = None if value is None else value * factor
    basis = f"单位换算：{original} → 基准 {canonical_unit}（系数 {factor:g}）"
    return UnitValue(
        raw=original,
        original_value=original_value,
        canonical_value=canonical_value,
        canonical_unit=canonical_unit,
        dimension=dimension,
        factor=factor,
        basis=basis,
    )


@dataclass(frozen=True)
class FrequencyValue:
    """频次解析结果：内部码 + 原表述 + 依据。"""

    code: str
    original: str
    interval_hours: float | None
    basis: str


def parse_frequency(text: str) -> FrequencyValue:
    """把频次别名映射到内部 freq_code，保留原表述；判不出抛失败。"""
    original = str(text).strip()
    if not original:
        raise NormalizeError("频次表述为空，判不出（禁止 UNKNOWN 兜底）")
    normalized = unicodedata.normalize("NFKC", original).strip().lower().replace(" ", "")
    if normalized in FREQUENCY_ALIASES:
        code, hours = FREQUENCY_ALIASES[normalized]
        return FrequencyValue(
            code=code,
            original=original,
            interval_hours=hours,
            basis=f"频次别名：{original} → {code}",
        )
    # 容忍混入其他词（如「q8h 口服」）：取最长的已知别名
    hits = [alias for alias in FREQUENCY_ALIASES if alias in normalized]
    if hits:
        alias = max(hits, key=len)
        code, hours = FREQUENCY_ALIASES[alias]
        return FrequencyValue(
            code=code,
            original=original,
            interval_hours=hours,
            basis=f"频次别名：{original} → {code}",
        )
    raise NormalizeError("频次表述无法映射到已知 freq_code")


@dataclass(frozen=True)
class CourseValue:
    """疗程解析结果：天数（单次为 None）+ 语义标签 + 原表述。"""

    days: float | None
    label: str
    original: str
    basis: str


def parse_course(text: str) -> CourseValue:
    """解析 N 日 / N 天 / 半月 / 一周 / N 周 / 月 / 单次 / 长期。

    「单次」不折算成 1 天，标 ``out_of_scope`` 候选；判不出抛失败。
    """
    original = str(text).strip()
    if not original:
        raise NormalizeError("疗程表述为空，判不出天数")
    normalized = unicodedata.normalize("NFKC", original).strip().lower()

    if normalized in ("单次", "单剂", "一次给药", "出院带药单次"):
        return CourseValue(
            days=None,
            label=COURSE_SINGLE,
            original=original,
            basis=f"疗程语义：{original} 为单次给药，不折算为 1 天，列 out_of_scope 候选",
        )
    if normalized in ("长期", "长期服用", "持续用药"):
        return CourseValue(
            days=None,
            label=COURSE_INDEFINITE,
            original=original,
            basis=f"疗程语义：{original} 为长期/持续用药，无固定天数",
        )
    if normalized in ("半月", "半个月"):
        return CourseValue(days=15.0, label=COURSE_FINITE, original=original, basis="疗程折算：半月=15日")
    if normalized in ("一周", "一星期"):
        return CourseValue(days=7.0, label=COURSE_FINITE, original=original, basis="疗程折算：一周=7日")
    if normalized in ("一个月", "一月"):
        return CourseValue(days=30.0, label=COURSE_FINITE, original=original, basis="疗程折算：月=30日（口径需人工确认）")

    weeks = re.match(r"^(\d+|[一二两三四五六七八九十]+)\s*(?:周|星期)(?:量)?$", normalized)
    if weeks:
        count = _number(weeks.group(1))
        if count is None or count <= 0:
            raise NormalizeError("周数无效")
        return CourseValue(
            days=count * 7.0,
            label=COURSE_FINITE,
            original=original,
            basis=f"疗程折算：{weeks.group(1)}周={count * 7:g}日",
        )

    days = re.match(r"^(\d+|[一二两三四五六七八九十]+)\s*[日天]?(?:量)?$", normalized)
    if days:
        count = _number(days.group(1))
        if count is None or count <= 0:
            raise NormalizeError("疗程天数无效")
        return CourseValue(
            days=count,
            label=COURSE_FINITE,
            original=original,
            basis=f"疗程折算：{days.group(1)}日={count:g}日",
        )

    raise NormalizeError("疗程表述无法折算为天数或明确的语义标签")


def parse_free_text(text: str) -> dict[str, str]:
    """从自由表述里抽取剂量/单位/频次/疗程片段；抽不到返回空字典，不抛错。

    结构化字段优先；本函数只在结构化字段缺失时兜底，不做任何数值猜测。
    """
    result: dict[str, str] = {}
    normalized = unicodedata.normalize("NFKC", str(text))

    lowered = normalized.lower()
    freq_hits = [alias for alias in FREQUENCY_ALIASES if alias in lowered]
    if freq_hits:
        result["freq"] = max(freq_hits, key=len)

    course_hits = [alias for alias in _COURSE_ALIASES if alias in normalized]
    for pattern in (r"(\d+)\s*[日天](?:量)?", r"(\d+)\s*周"):
        course_hits.extend(match.group(0) for match in re.finditer(pattern, normalized))
    if course_hits:
        result["course"] = max(course_hits, key=len)

    dose_match = re.search(
        r"(?:每次|每回|单次|一次|剂量)\s*(\d+(?:\.\d+)?|[一二两三四五六七八九十半]+|[一二三四五六七八九十]+分之[一二三四五六七八九十]+)\s*(mg|ug|μg|g|ml|IU|片|支|袋|毫克|微克|毫升|国际单位)?",
        normalized,
        re.IGNORECASE,
    )
    if not dose_match:
        dose_match = re.search(
            r"(\d+(?:\.\d+)?)\s*(mg|ug|μg|g|ml|IU|片|支|袋|毫克|微克|毫升|国际单位)",
            normalized,
            re.IGNORECASE,
        )
    if dose_match:
        result["dose"] = dose_match.group(1) + (dose_match.group(2) or "")
        if dose_match.group(2):
            result["unit"] = dose_match.group(2)
    return result
