"""五类冗余估测器测试：五个期望值、样本不足 None、纯函数可复现。"""

from __future__ import annotations

import json

from rxrec.engine.bloat import (
    ESTIMATORS,
    estimate_allergy_entry_density,
    estimate_for_route,
    estimate_lab_json_key_redundancy,
    estimate_narrative_ngram_repeat_rate,
    estimate_order_invalid_line_ratio,
    estimate_rx_duplicate_rate,
)

RX_ROWS = "药品名称,剂量\n阿莫西林,0.5\n阿莫西林,0.5\n布洛芬,0.2\n布洛芬,0.2\n对乙酰氨基酚,0.3\n对乙酰氨基酚,0.3"
ORDER_LINES = "医嘱号,药品名称\nO-1,阿莫西林\n\nO-2,布洛芬\n合计\n\n"
LAB_PAYLOAD = json.dumps(
    [
        {"项目": "白细胞", "结果": 7.2},
        {"项目": "中性粒", "结果": 0.65},
        {"项目": "血红蛋白", "结果": 130},
    ],
    ensure_ascii=False,
)
ALLERGY_ENTRIES = "青霉素过敏：皮疹\n青霉素过敏：皮疹\n磺胺过敏：瘙痒\n磺胺过敏：瘙痒\n头孢过敏：发热\n头孢过敏：发热"
NARRATIVE = "哈哈哈哈哈哈哈哈哈哈"


def test_five_expected_ratios() -> None:
    assert estimate_rx_duplicate_rate(RX_ROWS) == (0.5, 6)
    assert estimate_order_invalid_line_ratio(ORDER_LINES) == (0.5, 6)
    assert estimate_lab_json_key_redundancy(LAB_PAYLOAD) == (0.666667, 6)
    assert estimate_allergy_entry_density(ALLERGY_ENTRIES) == (0.5, 6)
    assert estimate_narrative_ngram_repeat_rate(NARRATIVE) == (0.875, 8)


def test_insufficient_sample_returns_none_not_low_score() -> None:
    assert estimate_rx_duplicate_rate("药品名称\n阿莫西林") == (None, 1)
    assert estimate_order_invalid_line_ratio("a\nb") == (None, 2)
    assert estimate_lab_json_key_redundancy('{"a":1}') == (None, 1)
    assert estimate_allergy_entry_density("青霉素过敏：皮疹") == (None, 1)
    assert estimate_narrative_ngram_repeat_rate("短") == (None, 0)


def test_pure_functions_are_reproducible() -> None:
    cases = [
        (estimate_rx_duplicate_rate, RX_ROWS),
        (estimate_order_invalid_line_ratio, ORDER_LINES),
        (estimate_lab_json_key_redundancy, LAB_PAYLOAD),
        (estimate_allergy_entry_density, ALLERGY_ENTRIES),
        (estimate_narrative_ngram_repeat_rate, NARRATIVE),
    ]
    for estimator, content in cases:
        assert estimator(content) == estimator(content)


def test_route_dispatch_covers_five_forms() -> None:
    assert set(ESTIMATORS) == {
        "external_rx",
        "local_order",
        "lab_json",
        "allergy",
        "narrative",
    }
    assert estimate_for_route("external_rx", RX_ROWS) == (0.5, 6)
    assert estimate_for_route("unknown", "任意") == (None, 0)


def test_invalid_json_is_not_mistaken_for_low_bloat() -> None:
    assert estimate_lab_json_key_redundancy("{bad json") == (None, 0)
