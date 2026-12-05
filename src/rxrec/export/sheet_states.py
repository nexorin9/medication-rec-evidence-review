"""审查表五态文案与状态标记（满数据 / 空 / 错 / 加载 / 模型降级）。

药师每天看的就这一张表，五态必须齐备，不能只做默认态。文案与几何标记取自
``design-system/tokens.json``（与终端渲染面同一份），颜色不单独承载含义：
每个状态标记都必须同时带文字标签（WCAG 1.4.1）。禁 emoji，只用几何字符
``● ○ ▲ ▼ ■ □ ▌``。

本模块是纯数据 + 纯函数：不读业务数据、不落盘，只产出文案与映射，供
XLSX 版式、CLI 摘要、README 三处共用同一套口径。
"""

from __future__ import annotations

from rxrec.render.tokens import marker, xlsx_tokens

#: 审查表五态（含满数据态）的固定键
SHEET_STATES: tuple[str, ...] = ("full", "empty", "error", "loading", "degraded")

#: 判定态 → 几何标记 + 文字标签（三档底色 + out_of_scope 中性档）
#: 标记取自令牌 marker.*，同时带文字标签，颜色不单独承载含义。
VERDICT_MARKERS: dict[str, str] = {
    "flagged": f"{marker('hit')} 命中待处理",
    "undecidable": f"{marker('undecidable')} 判不出待人工判断",
    "cleared": f"{marker('cleared')} 复核无问题",
    "out_of_scope": f"{marker('unavailable')} 不适用",
}

#: 严重度 → 标记（high 用命中标记，medium/low 用焦点标记，均带文字）
SEVERITY_MARKERS: dict[str, str] = {
    "high": f"{marker('hit')} 高",
    "medium": f"{marker('focus')} 中",
    "low": f"{marker('cleared')} 低",
}

#: 复核状态下拉取值（药师在 Excel 里勾选那一列）
#: 取值域与 docs/cli.md 写回字段规范一致。
REVIEW_STATUS_OPTIONS: tuple[str, ...] = ("已确认", "需修改", "不适用")


def _states() -> dict[str, object]:
    tokens = xlsx_tokens()
    result = tokens.get("sheet_states")
    return result if isinstance(result, dict) else {}


#: 五态文案的兜底（令牌缺项时报 KeyError，不静默降级到空串）——
#: 令牌里若定义了 sheet_states 就用令牌，否则用下列与 docs/DESIGN.md 一致的默认文案。
_FALLBACK_STATE_TEXT: dict[str, str] = {
    "full": f"{marker('hit')} 满数据：逐条列出命中判定，药师按行勾选复核状态",
    "empty": f"{marker('cleared')} 空态：外院记录 0 条 —— 核对表只保留本院医嘱对照列",
    "error": f"{marker('error')} 错态：请按提示补齐环境变量，或修正文件第 N 行的解析错误后重跑",
    "loading": f"{marker('loading')} 加载态：正在解析材料（--progress 开启时显示，非 TTY 与 CI 强制关闭）",
    "degraded": f"{marker('undecidable')} 模型复核未执行：本批仅跑确定性规则，禁止写回，须人工逐条复核",
}


def state_text(state: str) -> str:
    """取某态的文案（令牌优先，缺项用与文档一致的兜底）。"""
    if state not in SHEET_STATES:
        raise KeyError(f"审查表没有 {state} 这个状态")
    configured = _states().get(state)
    if isinstance(configured, str) and configured.strip():
        return configured
    return _FALLBACK_STATE_TEXT[state]


def all_state_texts() -> dict[str, str]:
    """五态文案全集（供测试与 README 对照表共用）。"""
    return {state: state_text(state) for state in SHEET_STATES}


def verdict_marker(verdict: str) -> str:
    """判定态 → 几何标记 + 文字标签；未知判定态显式报错。"""
    try:
        return VERDICT_MARKERS[verdict]
    except KeyError as exc:
        raise KeyError(f"判定态 {verdict} 没有对应的状态标记") from exc


def severity_marker(severity: str) -> str:
    """严重度 → 几何标记 + 文字标签。"""
    try:
        return SEVERITY_MARKERS[severity]
    except KeyError as exc:
        raise KeyError(f"严重度 {severity} 没有对应的状态标记") from exc


def degraded_header() -> str:
    """模型降级态在导出包头部的标注文案（写回门禁据此拒绝）。"""
    return "模型复核未执行"


__all__ = [
    "SHEET_STATES",
    "VERDICT_MARKERS",
    "SEVERITY_MARKERS",
    "REVIEW_STATUS_OPTIONS",
    "state_text",
    "all_state_texts",
    "verdict_marker",
    "severity_marker",
    "degraded_header",
]
