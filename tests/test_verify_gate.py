"""回归门禁：低于阈值非零退出、达阈值零退出、stderr 点名指标与实测值。"""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from rxrec import verify
from rxrec.verify import gate, verify_command

GOOD_METRICS = {
    "precision": 0.96,
    "recall": 0.95,
    "abstention_rate": 1.0,
    "basis_accuracy": 0.96,
    "evidence_localization_rate": 1.0,
}
LOW_METRICS = {
    "precision": 0.50,
    "recall": 0.70,
    "abstention_rate": 0.60,
    "basis_accuracy": 0.80,
    "evidence_localization_rate": 1.0,
}
EVIDENCE_BUG_METRICS = {
    **GOOD_METRICS,
    "evidence_localization_rate": 0.995,
}


def test_gate_passes_when_all_metrics_meet_thresholds() -> None:
    passed, failures = gate({"metrics": GOOD_METRICS})
    assert passed is True
    assert failures == []


def test_gate_lists_each_below_threshold_metric_with_value() -> None:
    passed, failures = gate({"metrics": LOW_METRICS})
    assert passed is False
    assert len(failures) == 4
    assert any("precision" in text and "0.500000" in text for text in failures)
    assert any("recall" in text and "0.700000" in text for text in failures)
    assert any("拒判率" in text and "0.600000" in text for text in failures)
    assert any("依据正确率" in text and "0.800000" in text for text in failures)
    assert all("0.90" in text or "0.85" in text or "0.80" in text for text in failures)


def test_gate_treats_evidence_below_one_as_implementation_bug() -> None:
    passed, failures = gate({"metrics": EVIDENCE_BUG_METRICS})
    assert passed is False
    assert len(failures) == 1
    message = failures[0]
    assert "证据定位率" in message
    assert "0.995000" in message
    assert "实现 bug" in message
    assert "不是模型精度问题" in message


def test_gate_honors_custom_thresholds() -> None:
    passed, failures = gate({"metrics": GOOD_METRICS}, {"precision": 0.99})
    assert passed is False
    assert any("precision" in text and "0.960000" in text for text in failures)


def test_cli_exits_nonzero_and_reports_metric_on_failure(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        verify,
        "evaluate_gold",
        lambda **_kwargs: {"metrics": LOW_METRICS, "gate": {"passed": False, "failures": []}},
    )
    result = CliRunner().invoke(verify_command, ["--out", str(tmp_path)])
    assert result.exit_code != 0
    assert "precision" in result.stderr
    assert "0.500000" in result.stderr
    assert "0.90" in result.stderr


def test_cli_exits_nonzero_with_distinct_bug_wording(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        verify,
        "evaluate_gold",
        lambda **_kwargs: {"metrics": EVIDENCE_BUG_METRICS, "gate": {"passed": True, "failures": []}},
    )
    result = CliRunner().invoke(verify_command, ["--out", str(tmp_path)])
    assert result.exit_code != 0
    assert "证据定位率" in result.stderr
    assert "实现 bug" in result.stderr
    assert "0.995000" in result.stderr


def test_cli_exits_zero_when_metrics_pass(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        verify,
        "evaluate_gold",
        lambda **_kwargs: {"metrics": GOOD_METRICS, "gate": {"passed": True, "failures": []}},
    )
    result = CliRunner().invoke(verify_command, ["--out", str(tmp_path)])
    assert result.exit_code == 0
    assert "verify 通过" in result.output


def test_cli_against_real_gold_writes_reports(tmp_path: Path) -> None:
    result = CliRunner().invoke(verify_command, ["--out", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "gold-matrix.json").exists()
    assert (tmp_path / "gold-matrix.md").exists()
