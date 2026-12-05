"""无损压密测试：五类各一例，字段集与关键值逐项相等。"""

from __future__ import annotations

import json

import pytest

from rxrec.engine.errors import ParseError, RowConservationError
from rxrec.engine.reformat import (
    ReformatResult,
    assert_lossless,
    reformat,
    reformat_allergy,
    reformat_external_rx,
    reformat_lab_json,
    reformat_local_order,
    reformat_narrative,
)
from rxrec.engine.router import ROUTE_UNKNOWN

EXTERNAL_RX = (
    "药品编码,药品名称,剂量,单位,频次,来源机构\n"
    "A001   阿莫西林   0.5   g   tid   ORG-1\n"
    "A002   布洛芬   0.2   g   bid   ORG-1"
)
LOCAL_ORDER = (
    "医嘱号,药品名称,剂量,单位,频次,疗程\n"
    "O-1,阿莫西林,0.5,g,tid,7\n"
    "医嘱号,药品名称,剂量,单位,频次,疗程\n"
    "O-2,布洛芬,0.2,g,bid,5\n"
    "合计"
)
LAB_JSON = '{\n  "检验项目": "血常规",\n  "白细胞": 7.2\n}'
ALLERGY = "青霉素过敏：皮疹\n磺胺过敏：瘙痒\n青霉素过敏：皮疹"
NARRATIVE = "入院记录：患者主诉咳嗽。\n（本段为病历模板内容）\n现病史：咳嗽三天。"


def test_external_rx_fields_and_values_conserved() -> None:
    result = reformat_external_rx(EXTERNAL_RX)
    assert result.before_fields == result.after_fields
    assert {"药品编码", "药品名称", "剂量", "单位", "频次", "来源机构"} <= result.before_fields
    for value in ("阿莫西林", "0.5", "g", "tid", "布洛芬", "0.2", "bid"):
        assert value in result.compressed
    assert len(result.compressed.splitlines()) == len(EXTERNAL_RX.splitlines())
    assert result.removed_noise


def test_local_order_removes_repeated_header_and_footer_without_shifting_anchors() -> None:
    result = reformat_local_order(LOCAL_ORDER)
    assert result.before_fields == result.after_fields
    lines = result.compressed.split("\n")
    assert lines[2] == "", "重复表头行必须置空保留行位"
    assert lines[4] == "", "页尾合计行必须置空保留行位"
    assert "O-2,布洛芬,0.2,g,bid,5" in result.compressed
    assert any("重复表头" in item for item in result.removed_noise)


def test_lab_json_parse_equivalence() -> None:
    result = reformat_lab_json(LAB_JSON)
    assert result.before_fields == result.after_fields
    assert json.loads(result.compressed) == json.loads(LAB_JSON)
    assert " " not in result.compressed.replace("患者", "")
    assert result.removed_noise


def test_allergy_merges_duplicate_paragraphs() -> None:
    result = reformat_allergy(ALLERGY)
    assert result.before_fields == result.after_fields
    assert result.before_fields == {"青霉素过敏", "磺胺过敏"}
    lines = result.compressed.split("\n")
    assert lines[2] == "", "重复段置空保留行位"
    assert any("重复" in item for item in result.removed_noise)


def test_narrative_drops_boilerplate_paragraph() -> None:
    result = reformat_narrative(NARRATIVE)
    assert result.before_fields == result.after_fields
    assert result.before_fields == {"入院记录", "现病史"}
    lines = result.compressed.splitlines()
    assert lines[1] == "", "样板段置空保留行位"
    assert any("样板段" in item for item in result.removed_noise)


def test_conservation_assertion_catches_field_loss() -> None:
    result = ReformatResult(
        compressed="a\tb",
        before_fields={"药名", "剂量"},
        after_fields={"药名"},
        removed_noise=[],
    )
    with pytest.raises(RowConservationError):
        assert_lossless("药名,剂量\na\t1", result, "external_rx")


def test_dispatcher_rejects_unknown_form() -> None:
    with pytest.raises(ParseError):
        reformat("任意文本", ROUTE_UNKNOWN)


def test_dispatcher_routes_five_forms() -> None:
    cases = [
        (EXTERNAL_RX, "external_rx"),
        (LOCAL_ORDER, "local_order"),
        (LAB_JSON, "lab_json"),
        (ALLERGY, "allergy"),
        (NARRATIVE, "narrative"),
    ]
    for content, route in cases:
        assert reformat(content, route).conserved
