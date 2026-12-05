"""双状态机测试：合法路径走通、非法跃迁被拒、前置条件缺失被拒、审计留痕。"""

from __future__ import annotations

import pytest

from rxrec.findings.model import VERDICTS
from rxrec.store.state import (
    REVIEW_STATES,
    TRANSITIONS,
    VERDICT_STATES,
    ReviewState,
    StateTransitionError,
    VerdictState,
    is_legal,
    review_transition,
    transition,
    transition_audit,
    verdict_transition,
)


def context(**overrides: object) -> dict[str, object]:
    """一个合格的药师上下文；用 overrides 制造前置条件缺失。"""
    ctx: dict[str, object] = {
        "who": "药师甲",
        "reviewer": "药师甲",
        "checked_ids": {"F-0000000001"},
        "supplement_note": "已补外院原件第 3 行",
        "receipt_confirmation": "药学工作站已签收 R-001",
        "human_confirmation": True,
        "basis": "C1 第十五条（一）5",
    }
    ctx.update(overrides)
    return ctx


# --------------------------------------------------------------------------
# 四态 / 六态各自成机
# --------------------------------------------------------------------------


def test_four_verdict_states_and_six_review_states_are_distinct() -> None:
    assert tuple(VERDICT_STATES) == tuple(VERDICTS) == (
        "flagged",
        "cleared",
        "undecidable",
        "out_of_scope",
    )
    assert REVIEW_STATES == (
        "draft",
        "pending_review",
        "submitted",
        "returned",
        "resubmitted",
        "closed",
    )
    assert set(TRANSITIONS) == {"verdict", "review"}


def test_full_legal_review_path() -> None:
    """draft → pending_review → submitted → returned → resubmitted → closed 全路径。"""
    audit: list[dict[str, str]] = []
    steps = [
        (ReviewState.DRAFT, "submit_for_review", ReviewState.PENDING_REVIEW),
        (ReviewState.PENDING_REVIEW, "submit", ReviewState.SUBMITTED),
        (ReviewState.SUBMITTED, "return", ReviewState.RETURNED),
        (ReviewState.RETURNED, "resubmit", ReviewState.RESUBMITTED),
        (ReviewState.RESUBMITTED, "close", ReviewState.CLOSED),
    ]
    for current, action, target in steps:
        assert is_legal(current, action, machine="review")
        assert review_transition(current, action, context(), audit_sink=audit) == target
    assert len(audit) == len(steps)
    assert [row["from"] for row in audit] == [step[0] for step in steps]
    assert [row["to"] for row in audit] == [step[2] for step in steps]


def test_returned_again_after_resubmit_is_legal() -> None:
    """重提后仍可被再次退回，退回后再补料重提。"""
    assert review_transition(ReviewState.RESUBMITTED, "return", context()) == ReviewState.RETURNED
    assert review_transition(ReviewState.RETURNED, "resubmit", context()) == ReviewState.RESUBMITTED


def test_all_legal_verdict_paths() -> None:
    """枚举判定态跃迁表中的每一条合法路径，逐条走通。"""
    audit: list[dict[str, str]] = []
    for (current, action), target in TRANSITIONS["verdict"].items():
        assert is_legal(current, action, machine="verdict")
        assert verdict_transition(current, action, context(), audit_sink=audit) == target
    assert len(audit) == len(TRANSITIONS["verdict"])


def test_verdict_and_review_machines_do_not_share_transitions() -> None:
    """两台状态机互不串线：submit 只属于复核单机。"""
    assert is_legal("pending_review", "submit", machine="review")
    assert not is_legal("flagged", "submit", machine="verdict")
    assert not is_legal("pending_review", "clear", machine="review")


# --------------------------------------------------------------------------
# 非法跃迁：不回退、不静默改
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("current", "action", "machine"),
    [
        (ReviewState.DRAFT, "submit", "review"),
        (ReviewState.CLOSED, "resubmit", "review"),
        (ReviewState.SUBMITTED, "submit_for_review", "review"),
        (VerdictState.OUT_OF_SCOPE, "clear", "verdict"),
        (VerdictState.CLEARED, "undecide", "verdict"),
        (ReviewState.DRAFT, "clear", "review"),
    ],
)
def test_illegal_transitions_are_rejected(current: str, action: str, machine: str) -> None:
    with pytest.raises(StateTransitionError) as excinfo:
        transition(current, action, context(), machine=machine)
    assert excinfo.value.machine == machine
    assert excinfo.value.current == current
    assert excinfo.value.action == action
    assert "不接受" in str(excinfo.value)


def test_unknown_action_is_rejected_not_silently_ignored() -> None:
    with pytest.raises(StateTransitionError, match="未知动作"):
        review_transition(ReviewState.DRAFT, "teleport", context())


def test_illegal_transition_writes_no_audit() -> None:
    audit: list[dict[str, str]] = []
    with pytest.raises(StateTransitionError):
        review_transition(ReviewState.DRAFT, "close", context(), audit_sink=audit)
    assert audit == [], "失败跃迁不得留下审计行"


# --------------------------------------------------------------------------
# 前置条件缺失被拒
# --------------------------------------------------------------------------


def test_submit_without_checked_ids_is_rejected() -> None:
    with pytest.raises(StateTransitionError, match="勾选项"):
        review_transition(
            ReviewState.PENDING_REVIEW,
            "submit",
            context(checked_ids=set()),
        )


def test_submit_without_reviewer_is_rejected() -> None:
    with pytest.raises(StateTransitionError, match="复核人"):
        review_transition(
            ReviewState.PENDING_REVIEW,
            "submit",
            context(reviewer="", who="药师乙"),
        )


def test_resubmit_without_supplement_note_is_rejected() -> None:
    with pytest.raises(StateTransitionError, match="补料说明"):
        review_transition(ReviewState.RETURNED, "resubmit", context(supplement_note="  "))


def test_close_without_receipt_confirmation_is_rejected() -> None:
    with pytest.raises(StateTransitionError, match="收件确认"):
        review_transition(
            ReviewState.RESUBMITTED,
            "close",
            context(receipt_confirmation="", receipt_no=""),
        )


def test_undecidable_to_cleared_without_human_confirmation_is_rejected() -> None:
    with pytest.raises(StateTransitionError, match="人工确认"):
        verdict_transition(
            VerdictState.UNDECIDABLE,
            "clear",
            context(human_confirmation=False),
        )


@pytest.mark.parametrize("actor", ["model", "tool", "system", "auto", "模型", "工具", "MODEL:gpt"])
def test_model_and_tools_never_advance_state(actor: str) -> None:
    """模型与工具（含带前缀的标识）一律不得推进任何状态。"""
    with pytest.raises(StateTransitionError, match="不得推进状态"):
        review_transition(ReviewState.PENDING_REVIEW, "submit", context(who=actor, reviewer=actor))
    with pytest.raises(StateTransitionError, match="不得推进状态"):
        verdict_transition(VerdictState.FLAGGED, "clear", context(who=actor, reviewer=actor))


def test_missing_actor_is_rejected() -> None:
    with pytest.raises(StateTransitionError, match="缺少操作人"):
        review_transition(ReviewState.DRAFT, "submit_for_review", context(who="", reviewer=""))


# --------------------------------------------------------------------------
# 审计
# --------------------------------------------------------------------------


def test_transition_audit_has_five_required_fields() -> None:
    row = transition_audit("draft", "pending_review", "药师甲", "2026-11-18T10:00:00", "C1")
    assert row == {
        "from": "draft",
        "to": "pending_review",
        "who": "药师甲",
        "when": "2026-11-18T10:00:00",
        "basis": "C1",
    }


def test_transition_audit_is_written_on_every_successful_transition() -> None:
    audit: list[dict[str, str]] = []
    review_transition(
        ReviewState.PENDING_REVIEW,
        "submit",
        context(when="2026-11-18T10:01:00", basis="C1 依据条款"),
        audit_sink=audit,
    )
    assert len(audit) == 1
    row = audit[0]
    assert row["from"] == ReviewState.PENDING_REVIEW
    assert row["to"] == ReviewState.SUBMITTED
    assert row["who"] == "药师甲"
    assert row["when"] == "2026-11-18T10:01:00"
    assert row["basis"] == "C1 依据条款"
    assert row["machine"] == "review"


def test_audit_sink_callback_receives_each_transition() -> None:
    rows: list[dict[str, str]] = []
    review_transition(ReviewState.DRAFT, "submit_for_review", context(), audit_sink=rows.append)
    verdict_transition(VerdictState.FLAGGED, "undecide", context(), audit_sink=rows.append)
    assert [row["machine"] for row in rows] == ["review", "verdict"]
