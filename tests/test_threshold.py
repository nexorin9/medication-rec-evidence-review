"""冗余门限决策器测试：两侧分支、等于门限、异常降级、配置缺失默认值。"""

from __future__ import annotations

from rxrec.engine.threshold import (
    ACTION_KEEP,
    ACTION_KEEP_TRUNCATED,
    ACTION_SKIP,
    DEFAULT_BLOAT_THRESHOLD,
    DEFAULT_FALLBACK_RATIO,
    ENV_BLOAT_THRESHOLD,
    ENV_FALLBACK_RATIO,
    ThresholdConfig,
    decide,
    load_threshold_config,
)


def test_two_sides_of_threshold() -> None:
    config = load_threshold_config(
        {ENV_BLOAT_THRESHOLD: "0.30", ENV_FALLBACK_RATIO: "1.00"}
    )
    decisions = decide({"high": 0.9, "low": 0.1}, config)
    by_key = {item.key: item for item in decisions}
    assert by_key["high"].action == ACTION_KEEP
    assert by_key["low"].action == ACTION_SKIP
    assert "0.9" in by_key["high"].reason and "0.3" in by_key["high"].reason
    assert "0.1" in by_key["low"].reason and "0.3" in by_key["low"].reason


def test_equality_goes_to_keep_side() -> None:
    config = ThresholdConfig(bloat_threshold=0.3, fallback_ratio=1.0)
    decision = decide({"border": 0.3}, config)[0]
    assert decision.action == ACTION_KEEP
    assert "等于门限" in decision.reason


def test_estimator_exception_degrades_to_keep_without_aborting_batch() -> None:
    config = ThresholdConfig(
        bloat_threshold=0.3,
        fallback_ratio=1.0,
        estimator_errors={"broken": "ValueError"},
    )
    decisions = decide({"broken": None, "healthy": 0.9}, config)
    assert len(decisions) == 2
    broken = next(item for item in decisions if item.key == "broken")
    assert broken.action == ACTION_KEEP
    assert "ValueError" in broken.reason and "1.0" in broken.reason


def test_insufficient_sample_marks_truncated() -> None:
    decision = decide({"unknown": None}, ThresholdConfig())[0]
    assert decision.action == ACTION_KEEP_TRUNCATED
    assert "样本不足" in decision.reason


def test_missing_config_uses_defaults_and_reports_them() -> None:
    config = load_threshold_config({})
    assert config.bloat_threshold == DEFAULT_BLOAT_THRESHOLD
    assert config.fallback_ratio == DEFAULT_FALLBACK_RATIO
    assert ENV_BLOAT_THRESHOLD in config.defaults_used
    assert ENV_FALLBACK_RATIO in config.defaults_used


def test_invalid_env_value_falls_back_to_default() -> None:
    config = load_threshold_config({ENV_BLOAT_THRESHOLD: "not-a-number"})
    assert config.bloat_threshold == DEFAULT_BLOAT_THRESHOLD
    assert ENV_BLOAT_THRESHOLD in config.defaults_used


def test_decide_is_deterministic() -> None:
    values = {"b": 0.9, "a": 0.1, "c": None}
    config = ThresholdConfig()
    first = [item.as_dict() for item in decide(values, config)]
    second = [item.as_dict() for item in decide(values, config)]
    assert first == second
    assert [item["key"] for item in first] == ["a", "b", "c"]
