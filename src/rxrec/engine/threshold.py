"""冗余门限决策器：三态 keep / skip / keep_truncated。

对应源产品主路径 `orchestrator.rs` 的门控：

    run_it = score >= bloat_threshold
          OR (reformat_ratio > offload_fallback_ratio AND score > 0)

本模块把那条门控简化为三态决策，并把**理由写成可查文字**——哪条估测值
越过了哪个门限，一眼能看出为什么留底、为什么跳过：

* ``keep``            —— 估测值大于等于门限，或估测器异常退化后保守留底；
* ``skip``            —— 估测值低于门限，不留底；
* ``keep_truncated``  —— 样本不足判不了，保守留底但标注截断态。

门限取自环境变量，缺失用默认值并**提示**（:attr:`ThresholdConfig.defaults_used`）。
边界纪律（docs/cli.md）：估测值**等于**门限走留底侧。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

ENV_BLOAT_THRESHOLD = "RXREC_BLOAT_THRESHOLD"
ENV_FALLBACK_RATIO = "RXREC_OFFLOAD_FALLBACK_RATIO"

DEFAULT_BLOAT_THRESHOLD = 0.30
DEFAULT_FALLBACK_RATIO = 1.00

ACTION_KEEP = "keep"
ACTION_SKIP = "skip"
ACTION_KEEP_TRUNCATED = "keep_truncated"
ACTIONS: tuple[str, ...] = (ACTION_KEEP, ACTION_SKIP, ACTION_KEEP_TRUNCATED)


@dataclass(frozen=True)
class Decision:
    """一条冗余门限决策（含可读理由）。"""

    key: str
    action: str
    value: float | None
    threshold: float
    reason: str

    def as_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "action": self.action,
            "value": self.value,
            "threshold": self.threshold,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ThresholdConfig:
    """决策器配置快照。

    ``estimator_errors`` 只放**异常类型名**（绝不放异常消息或载荷）；
    ``defaults_used`` 记录缺失或非法而回退默认值的环境变量名，供上游提示。
    """

    bloat_threshold: float = DEFAULT_BLOAT_THRESHOLD
    fallback_ratio: float = DEFAULT_FALLBACK_RATIO
    estimator_errors: dict[str, str] = field(default_factory=dict)
    defaults_used: tuple[str, ...] = ()


def _read_float(
    env: dict[str, str],
    name: str,
    default: float,
    defaults_used: list[str],
) -> float:
    """读一个浮点门限；缺失或非法回退默认值并记名提示（不记载荷）。"""
    raw = env.get(name)
    if raw is None or raw == "":
        defaults_used.append(name)
        logger.warning("环境变量 %s 缺失，使用默认值 %s", name, default)
        return default
    try:
        return float(raw)
    except (ValueError, TypeError):
        defaults_used.append(name)
        logger.warning("环境变量 %s 取值非法，使用默认值 %s", name, default)
        return default


def load_threshold_config(
    env: dict[str, str] | None = None,
    *,
    estimator_errors: dict[str, str] | None = None,
) -> ThresholdConfig:
    """从环境变量快照构建配置；缺失用默认值并提示。

    传入 ``estimator_errors`` 时按 key 记录估测器异常**类型名**，
    :func:`decide` 据此做保守留底，不整批崩。
    """
    snapshot = os.environ if env is None else env
    used: list[str] = []
    threshold = _read_float(snapshot, ENV_BLOAT_THRESHOLD, DEFAULT_BLOAT_THRESHOLD, used)
    fallback = _read_float(snapshot, ENV_FALLBACK_RATIO, DEFAULT_FALLBACK_RATIO, used)
    return ThresholdConfig(
        bloat_threshold=threshold,
        fallback_ratio=fallback,
        estimator_errors=dict(estimator_errors or {}),
        defaults_used=tuple(used),
    )


def decide(
    bloat_values: dict[str, float | None],
    config: ThresholdConfig | None = None,
) -> list[Decision]:
    """逐 key 给三态决策；按 key 排序保证输出确定。"""
    settings = config or load_threshold_config()
    threshold = settings.bloat_threshold
    decisions: list[Decision] = []
    for key in sorted(bloat_values):
        value = bloat_values[key]
        error_type = settings.estimator_errors.get(key)
        if error_type is not None:
            decisions.append(
                Decision(
                    key=key,
                    action=ACTION_KEEP,
                    value=value,
                    threshold=threshold,
                    reason=(
                        f"估测器 {error_type} 异常降级，按保守比例 "
                        f"{settings.fallback_ratio} 留底（不整批中止）"
                    ),
                )
            )
            continue
        if value is None:
            decisions.append(
                Decision(
                    key=key,
                    action=ACTION_KEEP_TRUNCATED,
                    value=None,
                    threshold=threshold,
                    reason=f"样本不足无法估测，保守留底并标注截断；门限 {threshold}",
                )
            )
            continue
        if value >= threshold:
            boundary = "（等于门限亦留底）" if value == threshold else ""
            decisions.append(
                Decision(
                    key=key,
                    action=ACTION_KEEP,
                    value=value,
                    threshold=threshold,
                    reason=f"估测值 {value} 越过门限 {threshold}{boundary}",
                )
            )
            continue
        decisions.append(
            Decision(
                key=key,
                action=ACTION_SKIP,
                value=value,
                threshold=threshold,
                reason=f"估测值 {value} 低于门限 {threshold}",
            )
        )
    return decisions


__all__ = [
    "ENV_BLOAT_THRESHOLD",
    "ENV_FALLBACK_RATIO",
    "DEFAULT_BLOAT_THRESHOLD",
    "DEFAULT_FALLBACK_RATIO",
    "ACTIONS",
    "ACTION_KEEP",
    "ACTION_SKIP",
    "ACTION_KEEP_TRUNCATED",
    "Decision",
    "ThresholdConfig",
    "load_threshold_config",
    "decide",
]
