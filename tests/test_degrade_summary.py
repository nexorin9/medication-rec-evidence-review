"""降级汇总测试：三路失败文案、受影响规则标「未执行」、两处数字一致。"""

from __future__ import annotations

from rxrec.adapters.base import SourceSummary
from rxrec.adapters.degrade import (
    RULE_STATUS_EXECUTED,
    RULE_STATUS_NOT_RUN,
    affected_rules,
    summarize_sources,
)


def summary(route: str, usable: bool, note: str = "") -> SourceSummary:
    return SourceSummary(
        source=route,
        source_org_code="EXT-037" if route == "regional_http" else "LOCAL",
        source_org_name="来源",
        source_type=route,
        route=route,
        usable=usable,
        note=note,
    )


def test_each_route_failure_names_source_and_reason() -> None:
    result = summarize_sources(
        [
            summary("regional_http", False, "401 认证失败"),
            summary("his_view", False, "连接失败"),
            summary("file_drop", False, "存在 error 级解析告警"),
        ]
    )
    header = result.header
    assert "区域平台不可用：401 认证失败" in header
    assert "本院 HIS 视图不可用：连接失败" in header
    assert "文件投递不可用：存在 error 级解析告警" in header
    assert "本批未执行规则：C1（跨机构重复给药）" in header


def test_affected_rules_mark_not_run_instead_of_cleared() -> None:
    rules = affected_rules(
        {"regional_http": False, "his_view": True, "file_drop": True}
    )
    assert len(rules) == 1
    rule = rules[0]
    assert rule["rule_id"] == "C1"
    assert rule["status"] == RULE_STATUS_NOT_RUN
    assert "区域平台" in rule["reason"]
    assert rule["status"] != "cleared"
    assert "cleared" not in str(rules)

    executed = affected_rules(
        {"regional_http": True, "his_view": True, "file_drop": True}
    )
    assert executed[0]["status"] == RULE_STATUS_EXECUTED
    assert executed[0]["reason"] == ""


def test_multiple_blocked_routes_are_all_named() -> None:
    rules = affected_rules({"regional_http": False, "his_view": False, "file_drop": True})
    assert rules[0]["status"] == RULE_STATUS_NOT_RUN
    assert "区域平台" in rules[0]["reason"]
    assert "本院 HIS 视图" in rules[0]["reason"]
    assert "文件投递" not in rules[0]["reason"]


def test_as_dict_and_render_header_numbers_agree() -> None:
    result = summarize_sources(
        [
            summary("regional_http", False, "401 认证失败"),
            summary("his_view", True),
            summary("file_drop", False, "脏行"),
        ]
    )
    payload = result.as_dict()
    rendered = result.render_header()

    assert payload["total_sources"] == 3
    assert payload["unavailable_count"] == 2
    assert payload["not_run_rule_count"] == 1
    assert f"共 {payload['total_sources']} 路来源" in rendered
    assert f"{payload['unavailable_count']} 路不可用" in rendered
    assert f"{payload['not_run_rule_count']} 条规则未执行" in rendered
    assert payload["header"] in rendered
    assert payload["affected_rules"][0]["status"] == RULE_STATUS_NOT_RUN
    assert [route["status"] for route in payload["routes"]] == ["不可用", "可用", "不可用"]


def test_all_sources_available_has_zero_counts() -> None:
    result = summarize_sources(
        [
            summary("regional_http", True),
            summary("his_view", True),
            summary("file_drop", True),
        ]
    )
    assert "各路来源均可用" in result.header
    assert result.unavailable_count == 0
    assert result.not_run_rule_count == 0
    assert result.rules[0]["status"] == RULE_STATUS_EXECUTED
