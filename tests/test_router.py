"""五形态内容路由测试：五类各一例、分派优先级、unknown 不静默吞。"""

from __future__ import annotations

from rxrec.engine.router import (
    BRANCH_BY_ROUTE,
    ROUTE_ALLERGY,
    ROUTE_EXTERNAL_RX,
    ROUTE_LAB_JSON,
    ROUTE_LOCAL_ORDER,
    ROUTE_NARRATIVE,
    ROUTE_UNKNOWN,
    Material,
    annotate_source,
    route_material,
)

EXTERNAL_RX = (
    "药品编码,药品名称,剂量,单位,频次,来源机构\n"
    "A001,阿莫西林,0.5,g,tid,ORG-1\n"
    "A002,布洛芬,0.2,g,bid,ORG-1"
)
LOCAL_ORDER = (
    "医嘱号,药品名称,剂量,单位,频次,疗程\n"
    "O-1,阿莫西林,0.5,g,tid,7\n"
    "O-2,布洛芬,0.2,g,bid,5"
)
LAB_JSON = '{"检验项目":"血常规","指标":{"白细胞":7.2,"中性粒细胞":0.65}}'
ALLERGY = "患者青霉素过敏，出现皮疹。既往对磺胺类药物过敏。"
NARRATIVE = "入院记录：患者主诉咳嗽三天。现病史：咳嗽伴低热，既往体健。"


def test_five_routes_each_hit() -> None:
    cases = [
        (Material("外院处方_脱敏样例.xlsx", EXTERNAL_RX, hint="处方"), ROUTE_EXTERNAL_RX),
        (Material("本院医嘱导出.csv", LOCAL_ORDER, hint="医嘱"), ROUTE_LOCAL_ORDER),
        (Material("检验结果.json", LAB_JSON), ROUTE_LAB_JSON),
        (Material("过敏史.txt", ALLERGY), ROUTE_ALLERGY),
        (Material("病历.txt", NARRATIVE), ROUTE_NARRATIVE),
    ]
    for material, expected_route in cases:
        decision = route_material(material)
        assert decision.route == expected_route, decision.as_dict()
        assert decision.material == material.source
        assert decision.branch == BRANCH_BY_ROUTE[expected_route]
        assert decision.hit_reason, "命中原因必须可查，不能只有结论"


def test_structured_row_beats_json() -> None:
    """结构化行优先于 JSON：既像表格又像 JSON 时走结构化支线。"""
    content = '[{"药品名称":"阿莫西林","剂量":"0.5"},{"药品名称":"布洛芬","剂量":"0.2"}]'
    decision = route_material(Material("外院处方.csv", content, hint="处方"))
    assert decision.route == ROUTE_EXTERNAL_RX
    assert "结构化" in decision.hit_reason


def test_json_beats_prose() -> None:
    """JSON 优先于散文：检验 JSON 里出现过敏词也不改判过敏史。"""
    content = '{"检验项目":"过敏原筛查","结果":"阴性"}'
    decision = route_material(Material("检验结果.json", content, hint="检验"))
    assert decision.route == ROUTE_LAB_JSON


def test_unknown_is_not_swallowed() -> None:
    """无法归类落 unknown，并带显式原因，不静默吞材料。"""
    material = Material("misc.txt", "一段没有可识别形态特征的普通文字")
    decision = route_material(material)
    assert decision.route == ROUTE_UNKNOWN
    assert decision.branch == BRANCH_BY_ROUTE[ROUTE_UNKNOWN]
    assert "unknown" in decision.hit_reason
    assert decision.hit_reason


def test_annotate_source_writes_route_into_evidence_source() -> None:
    decision = route_material(Material("外院处方_脱敏样例.xlsx", EXTERNAL_RX, hint="处方"))
    annotated = annotate_source(decision, "外院处方_脱敏样例.xlsx")
    assert annotated == "external_rx@外院处方_脱敏样例.xlsx"
    assert annotate_source(decision) == ROUTE_EXTERNAL_RX


def test_string_input_keeps_source() -> None:
    decision = route_material(ALLERGY, source="过敏史.txt")
    assert decision.route == ROUTE_ALLERGY
    assert decision.material == "过敏史.txt"
