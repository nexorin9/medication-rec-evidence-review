"""人工基线对照报告（task 43）测试。

reports/benchmark.md 存在且含基线值与实测值、含「经验推断」标注、无空占位。
"""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORT = PROJECT_ROOT / "reports" / "benchmark.md"


def test_benchmark_report_exists_and_is_substantive() -> None:
    assert REPORT.exists(), "reports/benchmark.md 必须落盘（惊艳点是可复算的数字）"
    text = REPORT.read_text(encoding="utf-8")
    assert len(text) > 400, "报告不能是空壳"


def test_baseline_marked_as_estimate_not_measurement() -> None:
    text = REPORT.read_text(encoding="utf-8")
    assert "经验推断" in text
    assert "待现场标定" in text
    assert "40" in text
    assert "不得当作实测值" in text or "不是实测值" in text


def test_report_has_baseline_and_measured_values() -> None:
    text = REPORT.read_text(encoding="utf-8")
    for step in ("抄外院条目", "找通用名", "翻规范找依据", "手写复核单"):
        assert step in text
    for stage in ("解析", "压密", "归一", "规则判定", "导出"):
        assert stage in text
    assert "人工复核" in text
    assert "20" in text, "抽查 20 条的口径要写明"


def test_no_empty_placeholders() -> None:
    text = REPORT.read_text(encoding="utf-8")
    for marker in ("TBD", "待补", "（填写）", "Phase 4 后续"):
        assert marker not in text
