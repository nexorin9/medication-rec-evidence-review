"""归一回归对照：数值可复算、列齐全、差值正确、结论非空、报告落盘。"""

from __future__ import annotations

from pathlib import Path

from rxrec.normalize.regression import (
    CSV_COLUMNS,
    GOLD_DIR,
    GROUP_BASELINE,
    GROUP_NORMALIZED,
    PROJECT_ROOT,
    RULES,
    build_comparison,
    build_conclusion,
    evaluate_normalization,
    fallback_cases,
    load_gold_cases,
    render_csv,
    run_full_report,
    write_reports,
)


def test_comparison_table_has_all_required_columns() -> None:
    assert CSV_COLUMNS == ("规则ID", "组别", "命中数", "误判数", "漏判数", "差值")
    header = render_csv(build_comparison(load_gold_cases())).splitlines()[0]
    assert header.split(",") == list(CSV_COLUMNS)


def test_every_rule_has_both_groups_and_zero_diff_rows_are_kept() -> None:
    rows = build_comparison(load_gold_cases())
    pairs = {(row.rule_id, row.group) for row in rows}
    assert pairs == {(rule, group) for rule in RULES for group in (GROUP_NORMALIZED, GROUP_BASELINE)}
    assert len(rows) == len(RULES) * 2
    # 与基线等价的规则必须留下差值为 0 的行，而不是被过滤掉
    c1_rows = [row for row in rows if row.rule_id == "C1"]
    assert c1_rows and c1_rows[0].diff == c1_rows[1].diff


def test_diff_formula_and_row_counts_are_consistent() -> None:
    for row in build_comparison(load_gold_cases()):
        assert row.diff == row.hits - row.false_positives - row.misses
        assert row.hits >= 0 and row.false_positives >= 0 and row.misses >= 0


def test_comparison_is_recomputable_from_same_fixture() -> None:
    cases = load_gold_cases()
    first = [row.as_tuple() for row in build_comparison(cases)]
    second = [row.as_tuple() for row in build_comparison(cases)]
    assert first == second


def test_reports_are_byte_identical_on_two_runs(tmp_path: Path) -> None:
    cases = load_gold_cases()
    rates = evaluate_normalization([entry for case in cases for entry in case.entries])
    rows = build_comparison(cases)
    out_a, out_b = tmp_path / "a", tmp_path / "b"
    csv_a, md_a = write_reports(rows, cases=cases, rates=rates, out_dir=out_a)
    csv_b, md_b = write_reports(rows, cases=cases, rates=rates, out_dir=out_b)
    assert csv_a.read_bytes() == csv_b.read_bytes()
    assert md_a.read_bytes() == md_b.read_bytes()


def test_conclusion_section_is_nonempty_and_mentions_false_positives() -> None:
    cases = load_gold_cases()
    conclusion = build_conclusion(build_comparison(cases), cases)
    assert "## 结论" in conclusion
    assert "新增误判" in conclusion
    assert len(conclusion.strip()) > 80


def test_reports_land_on_disk(tmp_path: Path) -> None:
    result = run_full_report(out_dir=tmp_path)
    report_dir = tmp_path
    assert (report_dir / "normalize-vs-baseline.csv").exists()
    assert (report_dir / "normalize-vs-baseline.md").exists()
    assert result["csv"] == report_dir / "normalize-vs-baseline.csv"
    assert (PROJECT_ROOT / "reports" / "normalize-vs-baseline.csv").exists()
    assert (PROJECT_ROOT / "reports" / "normalize-vs-baseline.md").exists()


def test_normalization_metrics_are_bounded() -> None:
    cases = load_gold_cases()
    rates = evaluate_normalization([entry for case in cases for entry in case.entries])
    assert set(("parse_success_rate", "undecidable_rate", "field_accuracy")) <= set(rates)
    for key in ("parse_success_rate", "undecidable_rate", "field_accuracy"):
        assert 0.0 <= float(rates[key]) <= 1.0
    assert int(rates["success"]) + int(rates["failed"]) == int(rates["total"])


def test_gold_is_preferred_and_fallback_is_deterministic() -> None:
    cases = load_gold_cases()
    if GOLD_DIR.is_dir():
        assert all(case.origin == "gold" for case in cases)
    fallback = fallback_cases()
    assert [(case.case_id, case.expected_rules) for case in fallback] == [
        (case.case_id, case.expected_rules) for case in fallback_cases()
    ]
