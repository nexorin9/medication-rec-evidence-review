"""五形态内容路由：按内容形态把材料分派到各自的支线。

对应源产品主路径的 `pipeline/mod.rs`：组合流水线按 `ContentType` 分派，
不同形态走不同变换链，且**没有任何一个变换销毁信息**。本模块把那一层
「按内容类型分派」改写到医院材料上：

    外院处方行 external_rx / 本院医嘱行 local_order / 检验 JSON lab_json /
    过敏史 allergy / 病历散文 narrative

分派规则（优先级固定，按 :func:`route_material` 内分派器顺序）：

    结构化行  >  JSON  >  散文（过敏史专支先于普通病历散文）

命中即返回 :class:`RouteDecision`，把「哪份材料、走了哪条支线、为什么命中」
全部记录成可查字段。归类不了落 ``unknown`` 并显式标注命中原因，
**绝不静默吞掉材料**。
"""

from __future__ import annotations

import json
from dataclasses import dataclass

# ---------------- 形态常量 ----------------

ROUTE_EXTERNAL_RX = "external_rx"
ROUTE_LOCAL_ORDER = "local_order"
ROUTE_LAB_JSON = "lab_json"
ROUTE_ALLERGY = "allergy"
ROUTE_NARRATIVE = "narrative"
ROUTE_UNKNOWN = "unknown"

#: 五条支线 + 兜底支线；顺序即分派优先级（结构化行 > JSON > 散文）
ROUTES: tuple[str, ...] = (
    ROUTE_EXTERNAL_RX,
    ROUTE_LOCAL_ORDER,
    ROUTE_LAB_JSON,
    ROUTE_ALLERGY,
    ROUTE_NARRATIVE,
    ROUTE_UNKNOWN,
)

#: 支线名 → 处理函数名，供编排器按名分派（可查、可断言）
BRANCH_BY_ROUTE: dict[str, str] = {
    ROUTE_EXTERNAL_RX: "branch_external_rx",
    ROUTE_LOCAL_ORDER: "branch_local_order",
    ROUTE_LAB_JSON: "branch_lab_json",
    ROUTE_ALLERGY: "branch_allergy",
    ROUTE_NARRATIVE: "branch_narrative",
    ROUTE_UNKNOWN: "branch_unknown",
}

#: 外院处方 / 本院医嘱的判别词（来源名与内容都查）
_EXTERNAL_MARKERS: tuple[str, ...] = ("外院", "院外", "处方", "external", "prescription", "rx")
_LOCAL_MARKERS: tuple[str, ...] = ("本院", "院内", "医嘱", "local", "order")
#: 表格化结构性信号（表头里至少出现一个即视为结构化行）
_STRUCTURED_MARKERS: tuple[str, ...] = (
    "药品编码",
    "药品名称",
    "通用名",
    "剂量",
    "单位",
    "频次",
    "给药途径",
    "开始日期",
    "疗程",
    "来源机构",
    "医嘱号",
    "drug_code",
    "dose_value",
    "freq_code",
    "source_org",
)
_ALLERGY_MARKERS: tuple[str, ...] = ("过敏", "变态反应", "不良反应", "皮试", "allergy")
_NARRATIVE_MARKERS: tuple[str, ...] = (
    "病历",
    "入院记录",
    "出院小结",
    "主诉",
    "现病史",
    "病程记录",
    "narrative",
)

#: 来源标注分隔符：``external_rx@外院处方.xlsx``，避免与行号定位串的冒号冲突
_SOURCE_ANNOTATION_SEP = "@"


@dataclass
class Material:
    """一份待分派的材料。

    ``source`` 是材料标识（文件名或逻辑名），``content`` 是原文；
    ``hint`` 是上游已确认的形态线索（可选），只参与分派、不改写原文。
    """

    source: str
    content: str
    hint: str = ""
    line_no: int = 0

    def as_dict(self) -> dict[str, object]:
        return {
            "source": self.source,
            "content": self.content,
            "hint": self.hint,
            "line_no": self.line_no,
        }


@dataclass(frozen=True)
class RouteDecision:
    """一次分派的可查记录。"""

    material: str
    route: str
    branch: str
    hit_reason: str

    def as_dict(self) -> dict[str, object]:
        return {
            "material": self.material,
            "route": self.route,
            "branch": self.branch,
            "hit_reason": self.hit_reason,
        }


def annotate_source(decision: RouteDecision, source: str = "") -> str:
    """把命中形态写进 ``evidence_refs.source``。

    传入 ``source`` 时返回 ``<route>@<source>``；不传时只返回形态名。
    证据引用保留原文件名，形态前缀让药师一眼看出这条依据来自哪类材料。
    """
    if not source:
        return decision.route
    return f"{decision.route}{_SOURCE_ANNOTATION_SEP}{source}"


def _matched(text: str, markers: tuple[str, ...]) -> list[str]:
    """返回命中词列表（按常量顺序，稳定可查）。"""
    lowered = text.casefold()
    return [marker for marker in markers if marker.casefold() in lowered]


def _structured_signals(material: Material) -> tuple[bool, str]:
    """结构化行判定：表头字段数 + 用药字段词。"""
    lines = [line for line in material.content.splitlines() if line.strip()]
    if not lines:
        return False, ""
    header = lines[0]
    delimiters = sum(1 for ch in header if ch in "\t,;|")
    markers = _matched(header + " " + material.hint, _STRUCTURED_MARKERS)
    if delimiters >= 2 and markers:
        return True, f"结构化行：表头含 {delimiters + 1} 个分隔字段，命中用药字段：{'、'.join(markers)}"
    return False, ""


def _decide_structured(material: Material) -> RouteDecision | None:
    """结构化行命中后，进一步区分外院处方行与本院医嘱行。"""
    is_structured, reason = _structured_signals(material)
    if not is_structured:
        return None
    haystack = f"{material.source} {material.hint} {material.content[:200]}"
    external = _matched(haystack, _EXTERNAL_MARKERS)
    local = _matched(haystack, _LOCAL_MARKERS)
    if external and not local:
        route = ROUTE_EXTERNAL_RX
        reason += f"；机构线索：{'、'.join(external)}"
    elif local and not external:
        route = ROUTE_LOCAL_ORDER
        reason += f"；机构线索：{'、'.join(local)}"
    else:
        # 结构化行但机构归属不明，落 unknown 并说明原因，不猜。
        return RouteDecision(
            material=material.source,
            route=ROUTE_UNKNOWN,
            branch=BRANCH_BY_ROUTE[ROUTE_UNKNOWN],
            hit_reason=f"结构化行但无法区分外院处方与本院医嘱（{reason}）",
        )
    return RouteDecision(
        material=material.source,
        route=route,
        branch=BRANCH_BY_ROUTE[route],
        hit_reason=reason,
    )


def _decide_lab_json(material: Material) -> RouteDecision | None:
    """可解析为 JSON 的材料走检验 JSON 支线。"""
    try:
        json.loads(material.content)
    except (ValueError, TypeError):
        return None
    label = _matched(f"{material.source} {material.hint} {material.content[:120]}", ("检验", "化验", "lab", "result"))
    reason = "内容可解析为 JSON"
    if label:
        reason += f"，检验线索：{'、'.join(label)}"
    return RouteDecision(
        material=material.source,
        route=ROUTE_LAB_JSON,
        branch=BRANCH_BY_ROUTE[ROUTE_LAB_JSON],
        hit_reason=reason,
    )


def _decide_prose(material: Material) -> RouteDecision | None:
    """散文分派：过敏史专支先于病历散文（更具体的形态优先）。"""
    haystack = f"{material.source} {material.hint} {material.content}"
    allergy = _matched(haystack, _ALLERGY_MARKERS)
    if allergy:
        return RouteDecision(
            material=material.source,
            route=ROUTE_ALLERGY,
            branch=BRANCH_BY_ROUTE[ROUTE_ALLERGY],
            hit_reason=f"散文命中过敏史线索：{'、'.join(allergy)}",
        )
    narrative = _matched(haystack, _NARRATIVE_MARKERS)
    if narrative:
        return RouteDecision(
            material=material.source,
            route=ROUTE_NARRATIVE,
            branch=BRANCH_BY_ROUTE[ROUTE_NARRATIVE],
            hit_reason=f"散文命中病历线索：{'、'.join(narrative)}",
        )
    return None


def route_material(material: Material | str, *, hint: str = "", source: str = "") -> RouteDecision:
    """把一份材料分派到五形态之一；无法归类显式落 ``unknown``。

    传入字符串时按 ``content`` 处理，``source`` 由关键字参数给出。
    分派顺序固定：结构化行 → JSON → 散文（过敏史 → 病历）→ unknown。
    """
    if isinstance(material, str):
        material = Material(source=source, content=material, hint=hint)

    for decider in (_decide_structured, _decide_lab_json, _decide_prose):
        decision = decider(material)
        if decision is not None:
            return decision

    return RouteDecision(
        material=material.source,
        route=ROUTE_UNKNOWN,
        branch=BRANCH_BY_ROUTE[ROUTE_UNKNOWN],
        hit_reason="内容既非结构化用药行、也非检验 JSON 或可识别散文，显式落 unknown",
    )


#: 便捷别名，便于编排器与测试调用
route = route_material


__all__ = [
    "ROUTES",
    "BRANCH_BY_ROUTE",
    "ROUTE_EXTERNAL_RX",
    "ROUTE_LOCAL_ORDER",
    "ROUTE_LAB_JSON",
    "ROUTE_ALLERGY",
    "ROUTE_NARRATIVE",
    "ROUTE_UNKNOWN",
    "Material",
    "RouteDecision",
    "annotate_source",
    "route_material",
    "route",
]
