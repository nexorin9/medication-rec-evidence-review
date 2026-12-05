"""部分来源不可用时的降级汇总。

一路取数失败不能静默当成「规则没命中」——受影响规则必须标 **未执行**，
并在 CLI 摘要与 manifest.json 里写清「哪一路、什么原因、没跑哪条规则」。
本模块只提供接口与一致的文案/数字口径，不改动 export/manifest.py 与 cli/main.py。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

from rxrec.adapters.base import SourceSummary

#: 路由代号 → 对外展示的来源名
ROUTE_LABELS: dict[str, str] = {
    "regional_http": "区域平台",
    "his_view": "本院 HIS 视图",
    "file_drop": "文件投递",
}

#: 规则号 → 规则名（与 rules/table.py 对齐；跨机构规则需三路齐备）
RULE_TITLES: dict[str, str] = {
    "C1": "跨机构重复给药",
}

#: 规则号 → 依赖的取数路由（任一不可用则未执行）
RULE_DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "C1": ("regional_http", "his_view", "file_drop"),
}

#: 规则执行状态：绝不使用 cleared（cleared 表示「规则未命中」，与「未执行」不同）
RULE_STATUS_NOT_RUN = "未执行"
RULE_STATUS_EXECUTED = "已执行"


def _label_for(key: str) -> str:
    """接受路由代号或来源摘要里的 source 名，统一成展示名。"""
    if key in ROUTE_LABELS:
        return ROUTE_LABELS[key]
    return key or "未知来源"


def affected_rules(status_map: Mapping[str, bool]) -> list[dict[str, str]]:
    """按各路可用状态给出受影响规则。

    任一依赖来源不可用 → 该规则状态为 ``未执行``（并在 reason 里点名来源）；
    否则为 ``已执行``。任何情况下都不输出 ``cleared``。
    """
    rules: list[dict[str, str]] = []
    for rule_id, dependencies in RULE_DEPENDENCIES.items():
        blocked = [
            _label_for(route)
            for route in dependencies
            if not status_map.get(route, True)
        ]
        rules.append(
            {
                "rule_id": rule_id,
                "title": RULE_TITLES.get(rule_id, rule_id),
                "status": RULE_STATUS_NOT_RUN if blocked else RULE_STATUS_EXECUTED,
                "reason": "、".join(blocked) + "不可用" if blocked else "",
            }
        )
    return rules


@dataclass
class DegradeSummary:
    """降级汇总：头部文案、各路状态、受影响规则与一致的数字口径。"""

    header: str
    routes: list[dict[str, object]] = field(default_factory=list)
    rules: list[dict[str, str]] = field(default_factory=list)
    total_sources: int = 0
    unavailable_count: int = 0
    not_run_rule_count: int = 0

    @property
    def not_run_rules(self) -> list[dict[str, str]]:
        return [rule for rule in self.rules if rule["status"] == RULE_STATUS_NOT_RUN]

    def as_dict(self) -> dict[str, object]:
        """进 manifest.json：文案、逐路状态、规则状态与数字口径。"""
        return {
            "header": self.header,
            "routes": [dict(route) for route in self.routes],
            "affected_rules": [dict(rule) for rule in self.rules],
            "total_sources": self.total_sources,
            "unavailable_count": self.unavailable_count,
            "not_run_rule_count": self.not_run_rule_count,
        }

    def render_header(self) -> str:
        """CLI 摘要文案：数字与 as_dict() 完全一致。"""
        return (
            f"{self.header}"
            f"（共 {self.total_sources} 路来源，"
            f"{self.unavailable_count} 路不可用，"
            f"{self.not_run_rule_count} 条规则未执行）"
        )


def summarize_sources(sources: list[SourceSummary]) -> DegradeSummary:
    """把各路来源摘要汇总为降级文案、状态清单与受影响规则。"""
    routes: list[dict[str, object]] = []
    status_map: dict[str, bool] = {}
    unavailable: list[str] = []

    for source in sources:
        route_key = source.route or source.source
        label = _label_for(route_key)
        usable = bool(source.usable)
        status_map[route_key] = usable
        routes.append(
            {
                "source": source.source,
                "route": route_key,
                "label": label,
                "source_org_code": source.source_org_code,
                "usable": usable,
                "status": "可用" if usable else "不可用",
                "reason": "" if usable else source.note,
            }
        )
        if not usable:
            reason = source.note.strip() or "原因未说明"
            unavailable.append(f"{label}不可用：{reason}")

    rules = affected_rules(status_map)
    not_run = [rule for rule in rules if rule["status"] == RULE_STATUS_NOT_RUN]

    if unavailable:
        rule_text = "、".join(
            f"{rule['rule_id']}（{rule['title']}）" for rule in not_run
        )
        header = "；".join(unavailable)
        if rule_text:
            header += f" —— 本批未执行规则：{rule_text}"
    else:
        header = "各路来源均可用，规则按常执行"

    return DegradeSummary(
        header=header,
        routes=routes,
        rules=rules,
        total_sources=len(sources),
        unavailable_count=len(unavailable),
        not_run_rule_count=len(not_run),
    )


__all__ = [
    "ROUTE_LABELS",
    "RULE_TITLES",
    "RULE_DEPENDENCIES",
    "RULE_STATUS_NOT_RUN",
    "RULE_STATUS_EXECUTED",
    "affected_rules",
    "DegradeSummary",
    "summarize_sources",
]
