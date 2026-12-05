"""混淆矩阵对拍：五个数可复算、与人工重算一致、明细守恒、报告落盘。"""

from __future__ import annotations

import csv
import json
from pathlib import Path

from rxrec.verify import DEFAULT_THRESHOLDS, METRIC_NAMES, evaluate_gold

REPORT_NAMES = ("gold-matrix.json", "gold-matrix.csv", "gold-matrix.md", "seed-parity.csv")


def _read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def test_report_lands_on_disk_with_five_metrics(tmp_path: Path) -> None:
    report = evaluate_gold(out_dir=tmp_path)
    path = tmp_path / "gold-matrix.json"
    assert path.exists()
    payload = json.loads(path.read_text(encoding="utf-8"))
    for name in METRIC_NAMES:
        assert name in payload["metrics"]
    assert payload["metrics"] == report["metrics"]
    assert all((tmp_path / name).exists() for name in REPORT_NAMES)


def test_two_runs_produce_identical_numbers_and_files(tmp_path: Path) -> None:
    left = evaluate_gold(out_dir=tmp_path / "a")
    right = evaluate_gold(out_dir=tmp_path / "b")
    assert left["metrics"] == right["metrics"]
    assert left["counts"] == right["counts"]
    assert left["false_positives"] == right["false_positives"]
    assert left["false_negatives"] == right["false_negatives"]
    for name in REPORT_NAMES:
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()


def test_metrics_meet_spec_thresholds(tmp_path: Path) -> None:
    report = evaluate_gold(out_dir=tmp_path)
    for name in METRIC_NAMES:
        assert report["metrics"][name] >= DEFAULT_THRESHOLDS[name], name
    # 证据定位率是确定性校验，必须 1.00，不是只过 0.99
    assert report["metrics"]["evidence_localization_rate"] == 1.0
    assert report["gate"]["passed"] is True


def test_manual_recompute_matches_report(tmp_path: Path) -> None:
    """按报告 CSV 的 outcome 列人工重算 TP/FP/FN/TN 与 precision/recall。"""
    report = evaluate_gold(out_dir=tmp_path)
    rows = _read_csv(tmp_path / "gold-matrix.csv")
    tp = sum(1 for row in rows if row["outcome"] == "TP")
    fp = sum(1 for row in rows if row["outcome"] == "FP")
    fn = sum(1 for row in rows if row["outcome"] == "FN")
    tn = sum(1 for row in rows if row["outcome"] == "TN")
    counts = report["counts"]
    assert (tp, fp, fn, tn) == (counts["tp"], counts["fp"], counts["fn"], counts["tn"])
    assert round(tp / (tp + fp), 6) == report["metrics"]["precision"]
    assert round(tp / (tp + fn), 6) == report["metrics"]["recall"]


def test_detail_counts_are_conserved(tmp_path: Path) -> None:
    report = evaluate_gold(out_dir=tmp_path)
    counts = report["counts"]
    assert len(report["false_positives"]) == counts["fp"]
    assert len(report["false_negatives"]) == counts["fn"]
    assert counts["tp"] + counts["fp"] == counts["positives"]
    assert counts["tn"] + counts["fn"] == counts["negatives"]
    assert counts["tp"] + counts["fp"] + counts["fn"] + counts["tn"] == counts["cases"]
    for detail in report["false_positives"] + report["false_negatives"]:
        assert {"case_id", "expected_verdict", "actual_verdict", "expected_basis",
                "actual_basis", "difference_reason"} <= set(detail)
        assert detail["difference_reason"] in {"依据错", "归一错", "算子错", "标注争议"}


def test_csv_rows_and_seed_parity(tmp_path: Path) -> None:
    report = evaluate_gold(out_dir=tmp_path)
    rows = _read_csv(tmp_path / "gold-matrix.csv")
    assert len(rows) == 60
    assert {row["outcome"] for row in rows} == {"TP", "FP", "FN", "TN"}
    seeds = _read_csv(tmp_path / "seed-parity.csv")
    assert len(seeds) == 10
    assert {row["gold_case_id"] for row in seeds} == {
        case["case_id"] for case in report["seed_parity"]["rows"]
    }
    assert all("特殊药品量限" in row["coverage_gap"] for row in seeds)


def test_markdown_and_json_carry_the_same_numbers(tmp_path: Path) -> None:
    report = evaluate_gold(out_dir=tmp_path)
    markdown = (tmp_path / "gold-matrix.md").read_text(encoding="utf-8")
    for value in report["metrics"].values():
        assert f"{value:.6f}" in markdown
    assert "最差三条规则及依据条款" in markdown
    assert "覆盖缺口" in markdown
