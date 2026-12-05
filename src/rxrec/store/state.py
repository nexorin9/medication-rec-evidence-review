"""双状态机：判定态与复核单态各自成机，互不串线。

两条轴是分开的：

* **判定态**（Finding 四态）描述一条结论本身是什么——命中、未命中、判不出、范围外。
  它由药师复核动作推进，引擎只给出初始结论，模型与工具永不推进它。
* **复核单态**（ReviewState 六态）描述一份复核单走到哪一步——
  草稿 → 待复核 → 已提交 → 已退回 → 已重提 → 已结案。
  提交只经 ``submit`` 路径，且只发药师勾选项；本模块不提供任何对外写回入口。

纪律：

1. 跃迁表 ``TRANSITIONS`` 是唯一合法来源；表里没有的（current, action）一律抛错，
   不回退、不静默改写成别的态；
2. 每次跃迁必须有人工 ``who``，模型 / 工具 / 系统标识不得推进任何状态；
3. 进入 ``submitted`` 要有勾选记录 + 复核人；``returned→resubmitted`` 要有补料说明；
   ``resubmitted→closed`` 要有收件确认；
4. 每次成功跃迁产出一条 ``transition_audit(from/to/who/when/basis)`` 审计字典。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Mapping

from rxrec.engine.errors import RxrecError
from rxrec.findings.model import VERDICTS

#: 判定态四态（与 findings.model.VERDICTS 同源，不另立一套名字）
VERDICT_STATES: tuple[str, ...] = VERDICTS


class VerdictState:
    """判定态常量容器。"""

    FLAGGED = "flagged"
    CLEARED = "cleared"
    UNDECIDABLE = "undecidable"
    OUT_OF_SCOPE = "out_of_scope"


class ReviewState:
    """复核单六态常量容器：draft → pending_review → submitted → returned → resubmitted → closed。"""

    DRAFT = "draft"
    PENDING_REVIEW = "pending_review"
    SUBMITTED = "submitted"
    RETURNED = "returned"
    RESUBMITTED = "resubmitted"
    CLOSED = "closed"

    ALL: tuple[str, ...] = (
        DRAFT,
        PENDING_REVIEW,
        SUBMITTED,
        RETURNED,
        RESUBMITTED,
        CLOSED,
    )


REVIEW_STATES: tuple[str, ...] = ReviewState.ALL


class StateTransitionError(RxrecError):
    """非法跃迁或前置条件缺失：失败即中止，不做静默兜底。"""

    def __init__(
        self,
        *,
        machine: str,
        current: str,
        action: str,
        reason: str = "",
    ) -> None:
        detail = f"：{reason}" if reason else ""
        super().__init__(
            f"状态机 {machine} 不接受从 {current!r} 执行 {action!r}{detail}",
            hint="请按 TRANSITIONS 中登记的合法跃迁推进，并补齐前置条件",
        )
        self.machine = machine
        self.current = current
        self.action = action
        self.reason = reason


#: 判定态合法跃迁：(当前态, 动作) → 新态。
#:
#: ``undecidable → cleared`` 必须人工确认（见 _check_preconditions），
#: 引擎与模型都无权把「判不出」清成「无问题」。
VERDICT_TRANSITIONS: dict[tuple[str, str], str] = {
    (VerdictState.FLAGGED, "clear"): VerdictState.CLEARED,
    (VerdictState.FLAGGED, "undecide"): VerdictState.UNDECIDABLE,
    (VerdictState.FLAGGED, "scope_out"): VerdictState.OUT_OF_SCOPE,
    (VerdictState.UNDECIDABLE, "flag"): VerdictState.FLAGGED,
    (VerdictState.UNDECIDABLE, "clear"): VerdictState.CLEARED,
    (VerdictState.UNDECIDABLE, "scope_out"): VerdictState.OUT_OF_SCOPE,
    (VerdictState.CLEARED, "flag"): VerdictState.FLAGGED,
    (VerdictState.OUT_OF_SCOPE, "flag"): VerdictState.FLAGGED,
}

#: 复核单合法跃迁：(当前态, 动作) → 新态。
#:
#: 只允许向前推进；被退回后可重提，重提后仍可被再次退回，但不会跳步回退。
REVIEW_TRANSITIONS: dict[tuple[str, str], str] = {
    (ReviewState.DRAFT, "submit_for_review"): ReviewState.PENDING_REVIEW,
    (ReviewState.PENDING_REVIEW, "submit"): ReviewState.SUBMITTED,
    (ReviewState.SUBMITTED, "return"): ReviewState.RETURNED,
    (ReviewState.RETURNED, "resubmit"): ReviewState.RESUBMITTED,
    (ReviewState.RESUBMITTED, "return"): ReviewState.RETURNED,
    (ReviewState.RESUBMITTED, "close"): ReviewState.CLOSED,
}

#: 两台状态机的合法跃迁总表（机器名 → {(当前态, 动作): 新态}）
TRANSITIONS: dict[str, dict[tuple[str, str], str]] = {
    "verdict": VERDICT_TRANSITIONS,
    "review": REVIEW_TRANSITIONS,
}

#: 判断态动作 / 复核单动作取值域
VERDICT_ACTIONS: tuple[str, ...] = ("flag", "clear", "undecide", "scope_out")
REVIEW_ACTIONS: tuple[str, ...] = ("submit_for_review", "submit", "return", "resubmit", "close")

#: 禁止推进状态的非人工主体（模型、工具、系统、自动化都不算药师）
_NON_HUMAN_ACTORS: frozenset[str] = frozenset(
    {
        "model",
        "tool",
        "system",
        "auto",
        "automation",
        "ai",
        "bot",
        "模型",
        "工具",
        "系统",
        "自动",
        "自动化",
    }
)


def is_legal(current: str, action: str, *, machine: str = "review") -> bool:
    """该跃迁是否已登记在合法表里（不检查前置条件）。"""
    table = TRANSITIONS.get(machine)
    return table is not None and (current, action) in table


def _actor(context: Mapping[str, Any]) -> str:
    """取操作者：``who`` 优先，缺省回落到 ``reviewer``。"""
    who = str(context.get("who") or context.get("reviewer") or "").strip()
    return who


def _check_human(machine: str, current: str, action: str, context: Mapping[str, Any]) -> str:
    """模型与工具永不推进状态：非人工主体一律拒绝。"""
    who = _actor(context)
    if not who:
        raise StateTransitionError(
            machine=machine,
            current=current,
            action=action,
            reason="缺少操作人 who，无人签字的状态跃迁无效",
        )
    lowered = who.lower()
    if lowered in _NON_HUMAN_ACTORS or lowered.startswith(("model:", "tool:", "system:", "auto:")):
        raise StateTransitionError(
            machine=machine,
            current=current,
            action=action,
            reason=f"{who!r} 不是人工复核主体，模型与工具不得推进状态",
        )
    return who


def _check_preconditions(
    machine: str,
    current: str,
    action: str,
    target: str,
    context: Mapping[str, Any],
) -> None:
    """按目标态检查前置条件；缺失即抛错，不降级、不跳过。"""
    if target == ReviewState.PENDING_REVIEW or target == ReviewState.SUBMITTED:
        checked = context.get("checked_ids")
        if not checked:
            raise StateTransitionError(
                machine=machine,
                current=current,
                action=action,
                reason="缺少药师勾选项 checked_ids，提交不能替药师做决定",
            )
        if not str(context.get("reviewer") or "").strip():
            raise StateTransitionError(
                machine=machine,
                current=current,
                action=action,
                reason="缺少复核人 reviewer，复核单不能无人签字",
            )
    if current == ReviewState.RETURNED and target == ReviewState.RESUBMITTED:
        note = str(context.get("supplement_note") or "").strip()
        if not note:
            raise StateTransitionError(
                machine=machine,
                current=current,
                action=action,
                reason="退回后重提必须补齐补料说明 supplement_note",
            )
    if target == ReviewState.CLOSED:
        receipt = str(context.get("receipt_confirmation") or context.get("receipt_no") or "").strip()
        if not receipt:
            raise StateTransitionError(
                machine=machine,
                current=current,
                action=action,
                reason="结案必须有收件确认 receipt_confirmation",
            )
    if current == VerdictState.UNDECIDABLE and target == VerdictState.CLEARED:
        if not context.get("human_confirmation"):
            raise StateTransitionError(
                machine=machine,
                current=current,
                action=action,
                reason="判不出的条目须经人工确认才能清成 cleared",
            )


def transition_audit(
    from_state: str,
    to_state: str,
    who: str,
    when: str | None = None,
    basis: str = "",
    *,
    machine: str = "",
) -> dict[str, str]:
    """一次跃迁的审计行：从哪来、到哪去、谁、何时、凭什么。"""
    entry: dict[str, str] = {
        "from": from_state,
        "to": to_state,
        "who": who,
        "when": when or datetime.now().replace(microsecond=0).isoformat(),
        "basis": basis,
    }
    if machine:
        entry["machine"] = machine
    return entry


def transition(
    current: str,
    action: str,
    context: Mapping[str, Any] | None = None,
    *,
    machine: str = "review",
    audit_sink: Callable[[dict[str, str]], None] | Callable[[list[dict[str, str]]], None] | None = None,
) -> str:
    """执行一次状态跃迁，返回新态。

    ``audit_sink`` 可为接收单条审计字典的回调，也可为 ``list``（就地追加）——
    审计失败与状态变更同样视为失败，不做「状态改了但没留痕」的半成品。
    """
    ctx: Mapping[str, Any] = context or {}
    table = TRANSITIONS.get(machine)
    if table is None:
        raise StateTransitionError(machine=machine, current=current, action=action, reason="未知状态机")
    key = (current, action)
    if key not in table:
        known = sorted(st for st, act in table if act == action)
        reason = (
            f"未知动作 {action!r}"
            if not known
            else f"从 {current!r} 不能执行 {action!r}；该动作仅允许态：{'、'.join(known)}"
        )
        raise StateTransitionError(machine=machine, current=current, action=action, reason=reason)

    who = _check_human(machine, current, action, ctx)
    target = table[key]
    _check_preconditions(machine, current, action, target, ctx)

    basis = str(ctx.get("basis") or "")
    entry = transition_audit(current, target, who, ctx.get("when"), basis, machine=machine)
    if audit_sink is not None:
        if isinstance(audit_sink, list):
            audit_sink.append(entry)
        else:
            audit_sink(entry)
    return target


def verdict_transition(
    current: str,
    action: str,
    context: Mapping[str, Any] | None = None,
    **kwargs: Any,
) -> str:
    """判定态专用跃迁入口。"""
    return transition(current, action, context, machine="verdict", **kwargs)


def review_transition(
    current: str,
    action: str,
    context: Mapping[str, Any] | None = None,
    **kwargs: Any,
) -> str:
    """复核单态专用跃迁入口。"""
    return transition(current, action, context, machine="review", **kwargs)


__all__ = [
    "REVIEW_ACTIONS",
    "REVIEW_STATES",
    "REVIEW_TRANSITIONS",
    "TRANSITIONS",
    "VERDICT_ACTIONS",
    "VERDICT_STATES",
    "VERDICT_TRANSITIONS",
    "ReviewState",
    "StateTransitionError",
    "VerdictState",
    "is_legal",
    "review_transition",
    "transition",
    "transition_audit",
    "verdict_transition",
]
