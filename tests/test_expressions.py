"""剂量 / 单位 / 频次 / 疗程口语解析：分数、混写、中文频次、判不出不兜底。"""

from __future__ import annotations

import pytest

from rxrec.normalize.expressions import (
    NormalizeError,
    NeedsContextError,
    parse_course,
    parse_dose,
    parse_free_text,
    parse_frequency,
    parse_unit,
)
from rxrec.normalize.schema import COURSE_SINGLE


def test_fraction_and_chinese_numeral_dose() -> None:
    assert parse_dose("半片").value == 0.5
    assert parse_dose("一片半").value == 1.5
    assert parse_dose("三分之一").value == pytest.approx(1 / 3)
    assert parse_dose("0.5mg").value == 0.5
    assert parse_dose("七").value == 7.0
    assert parse_dose("12").value == 12.0


def test_context_dependent_tablet_fraction_is_marked_not_guessed() -> None:
    dose = parse_dose("每次半片")
    assert dose.value == 0.5
    assert dose.needs_context is True
    assert dose.unit_hint == "片"
    assert "需结合单片规格" in dose.basis
    assert issubclass(NeedsContextError, NormalizeError)


def test_unit_conversion_keeps_original_and_canonical_value() -> None:
    half_gram = parse_unit("0.5g")
    five_hundred_mg = parse_unit("500mg")
    assert half_gram.canonical_value == five_hundred_mg.canonical_value == 500.0
    assert half_gram.canonical_unit == five_hundred_mg.canonical_unit == "mg"
    assert half_gram.original_value == 0.5
    assert five_hundred_mg.original_value == 500.0
    assert parse_unit("g", value=0.5).canonical_value == 500.0
    assert parse_unit("ug", value=250).canonical_value == pytest.approx(0.25)
    assert parse_unit("IU").canonical_unit == "IU"


def test_frequency_aliases_q8h_and_chinese() -> None:
    assert parse_frequency("q8h").code == "q8h"
    assert parse_frequency("每8小时一次").code == "q8h"
    assert parse_frequency("每日三次").code == "tid"
    assert parse_frequency("q6h").code == "q6h"
    assert parse_frequency("qd").original == "qd"


def test_every_other_day_is_a_distinct_code() -> None:
    parsed = parse_frequency("隔日一次")
    assert parsed.code == "qod"
    assert parsed.original == "隔日一次"
    assert parsed.interval_hours == 48.0


def test_prn_is_a_distinct_code() -> None:
    parsed = parse_frequency("必要时")
    assert parsed.code == "prn"
    assert parsed.interval_hours is None
    assert parse_frequency("prn").code == "prn"


def test_course_parsing_and_single_dose_not_counted_as_one_day() -> None:
    assert parse_course("半月").days == 15.0
    assert parse_course("一周").days == 7.0
    assert parse_course("2周").days == 14.0
    assert parse_course("7天").days == 7.0
    single = parse_course("单次")
    assert single.days is None
    assert single.label == COURSE_SINGLE
    assert "不折算为 1 天" in single.basis


def test_undecidable_inputs_raise_instead_of_returning_defaults() -> None:
    cases = [
        lambda: parse_dose("适量"),
        lambda: parse_dose("遵医嘱"),
        lambda: parse_unit("匙"),
        lambda: parse_frequency("每次半片"),
        lambda: parse_course("随便"),
    ]
    for func in cases:
        with pytest.raises(NormalizeError):
            func()
    # 显式确认没有任何对象被返回，也没有 0 / UNKNOWN 默认值
    returned = []
    for func in cases:
        try:
            returned.append(func())
        except NormalizeError:
            pass
    assert returned == []


def test_parse_free_text_extracts_segments_without_guessing() -> None:
    segments = parse_free_text("每次半片 qd 半月")
    assert segments["freq"] == "qd"
    assert segments["course"] == "半月"
    assert parse_dose(segments["dose"]).needs_context is True
