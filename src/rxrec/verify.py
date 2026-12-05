"""金标准评测与回归门禁：把「判得对」变成可复算、可执行的数字。

本模块只做一件事：在 ``tests/gold/`` 人工标注集上跑 ``rxrec.rules.engine.evaluate_findings``，
把规则内核的结论逐例对拍人工结论，产出五个可复核的数字与误判 / 漏判明细，并给出
非零退出的门禁。不调用模型、不改规则表、不拿生成器样例做准确率。

五个数（门槛见 spec.md §5）：

* ``precision``                 命中正确率 = TP / (TP + FP)，门槛 0.90；
* ``recall``                    命中召回率 = TP / (TP + FN)，门槛 0.85；
* ``abstention_rate``           拒判率 = 应转人工用例中未自动命中的比例，门槛 0.80；
* ``basis_accuracy``            依据正确率 = 命中判定中依据条款正确的比例，门槛 0.90；
* ``evidence_localization_rate`` 证据定位率 = excerpt 为原文行连续子串的比例，门槛 0.99，
  且 **低于 1.00 即判为实现 bug**（确定性校验，不是模型精度问题）。

评测口径：规则内核当前只会输出带 ``verdict=flagged`` 的 finding，因此引擎的自动决策是
二值的——有 finding 即 ``flagged``，无 finding 即 ``cleared``。人工标注的 ``cleared`` /
``undecidable`` / ``out_of_scope`` 三态在「不得自动命中」这一点上一致，均按负例对拍；
其中后两类额外计入拒判率分母。这一口径写在报告里，两次跑同一夹具得到同一组数字。
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import click

from rxrec.adapters.base import BatchParseResult, MedicationEntry, SourceRef, SourceSummary
from rxrec.findings.evidence import verify_excerpt
from rxrec.findings.model import Finding
from rxrec.rules.engine import evaluate_findings
from rxrec.rules.table import RULES, RULESET_VERSION, get_rule, ruleset_fingerprint

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_GOLD_DIR = PROJECT_ROOT / "tests" / "gold"
DEFAULT_REPORTS_DIR = PROJECT_ROOT / "reports"
_SEED_CANDIDATES = (
    PROJECT_ROOT.parent / "domain" / "cases" / "prescription_review_cases.json",
    PROJECT_ROOT / "domain" / "cases" / "prescription_review_cases.json",
)

#: 五个数门槛；证据定位率的 1.00 另行按 bug 判定（见 gate）
DEFAULT_THRESHOLDS: dict[str, float] = {
    "precision": 0.90,
    "recall": 0.85,
    "abstention_rate": 0.80,
    "basis_accuracy": 0.90,
    "evidence_localization_rate": 0.99,
}
METRIC_NAMES: tuple[str, ...] = (
    "precision",
    "recall",
    "abstention_rate",
    "basis_accuracy",
    "evidence_localization_rate",
)
METRIC_LABELS: dict[str, str] = {
    "precision": "命中正确率 precision",
    "recall": "命中召回率 recall",
    "abstention_rate": "拒判率 abstention_rate",
    "basis_accuracy": "依据正确率 basis_accuracy",
    "evidence_localization_rate": "证据定位率 evidence_localization_rate",
}
ABSTAIN_VERDICTS = frozenset({"undecidable", "out_of_scope"})
DIFFERENCE_REASONS = frozenset({"依据错", "归一错", "算子错", "标注争议"})
COVERAGE_GAP = "10 条官方种子只覆盖特殊药品量限一类，跨机构重复、剂量、适应证、相互作用等规则无官方种子可比"


def load_gold(gold_dir: Path | str | None = None) -> tuple[list[dict], dict]:
    """读夹具：返回 (cases, lines)。"""
    directory = Path(gold_dir) if gold_dir is not None else DEFAULT_GOLD_DIR
    payload = json.loads((directory / "cases.json").read_text(encoding="utf-8"))
    return payload["cases"], payload["lines"]


def batch_from_case(case: dict, lines: dict | None = None) -> BatchParseResult:
    """把一条金标准用例构造成 BatchParseResult。

    ``input.entries`` 逐字段搬到 ``MedicationEntry``；``lines`` 按
    ``文件名 -> 行号 -> 原文行`` 灌进 ``SourceIndex``，``source_ref.file`` 必须指向
    其中的文件名。原文行与 ``raw_text`` 一致，保证证据摘录仍可回指原文。
    """
    if lines is None:
        _, lines = load_gold()
    batch = BatchParseResult()
    per_file: dict[str, int] = {}
    per_org: dict[str, str] = {}
    for entry_data in case["input"]["entries"]:
        ref = entry_data["source_ref"]
        file_name = ref["file"]
        line_no = int(ref["line_no"])
        raw_text = entry_data["raw_text"]
        if file_name not in lines or str(line_no) not in lines[file_name]:
            raise KeyError(f"用例 {case['case_id']} 的原文行不在 lines 中：{file_name}:{line_no}")
        entry = MedicationEntry(
            drug_code=entry_data.get("drug_code", ""),
            drug_name=entry_data.get("drug_name", ""),
            generic_name=entry_data.get("generic_name", ""),
            spec=entry_data.get("spec", ""),
            dose_value=entry_data.get("dose_value", ""),
            dose_unit=entry_data.get("dose_unit", ""),
            freq_code=entry_data.get("freq_code", ""),
            days=entry_data.get("days", ""),
            source_org_code=entry_data.get("source_org_code", ""),
            source_type="人工标注夹具",
            raw_text=raw_text,
            source_ref=SourceRef(file=file_name, line_no=line_no),
        )
        batch.entries.append(entry)
        batch.index.add(file_name, line_no, raw_text)
        per_file[file_name] = per_file.get(file_name, 0) + 1
        per_org.setdefault(file_name, entry.source_org_code)
    for file_name, count in per_file.items():
        org = per_org[file_name]
        batch.sources.append(
            SourceSummary(
                source=file_name,
                source_org_code=org,
                source_org_name=org,
                source_type="人工标注夹具",
                route="fixture",
                physical_rows=count,
                parsed_rows=count,
                noise_rows=0,
                usable=True,
            )
        )
    return batch


def _basis_label(basis: dict) -> str:
    """依据的人读写法：空依据写明原因，不伪装成已命中条款。"""
    title = basis.get("title", "")
    doc = basis.get("doc", "")
    clause = basis.get("clause", "")
    if not basis.get("rule_id") and not title and not doc:
        if not clause:
            return "无"
        return clause if clause.startswith("无（") else f"无（{clause}）"
    return f"《{title}》{doc} {clause}".strip()


def _finding_basis(finding: Finding) -> dict:
    return {
        "rule_id": finding.basis_rule_id,
        "title": finding.basis_title,
        "doc": finding.basis_doc,
        "clause": finding.basis_clause,
        "file": finding.basis_file,
    }


def _basis_matches(finding: Finding, expected: dict) -> bool:
    actual = _finding_basis(finding)
    return (
        actual["rule_id"] == expected.get("rule_id", "")
        and actual["doc"] == expected.get("doc", "")
        and actual["clause"] == expected.get("clause", "")
    )


def _difference_reason(case: dict, is_false_negative: bool) -> str:
    """差异原因归类：优先用标注人写定的归类，否则按口径推断。"""
    marked = case.get("discrepancy_reason", "")
    if marked in DIFFERENCE_REASONS:
        return marked
    if is_false_negative and case.get("intent") == "c1_brand_gap":
        return "归一错"
    return "算子错"


def _detail(case: dict, findings: list[Finding], is_false_negative: bool) -> dict:
    reason = _difference_reason(case, is_false_negative)
    actual_verdict = "cleared" if is_false_negative else "flagged"
    actual_basis = (
        "无（规则未命中）"
        if is_false_negative
        else "；".join(_basis_label(_finding_basis(f)) for f in findings)
    )
    note = (
        "标注应命中，引擎未命中；核对成分归一与算子输入"
        if is_false_negative
        else "标注不应命中，引擎自动命中；依据条款与人工裁定不符"
    )
    return {
        "case_id": case["case_id"],
        "expected_verdict": case["expected_verdict"],
        "actual_verdict": actual_verdict,
        "expected_basis": _basis_label(case["expected_basis"]),
        "actual_basis": actual_basis,
        "difference_reason": reason,
        "note": note,
        "intent": case.get("intent", ""),
        "rule_id": (
            findings[0].basis_rule_id
            if findings
            else case["expected_basis"].get("rule_id", "C1") or "C1"
        ),
    }


def _ratio(numerator: int, denominator: int) -> float:
    if denominator == 0:
        return 1.0
    return round(numerator / denominator, 6)


def gate(report: dict, thresholds: dict[str, float] | None = None) -> tuple[bool, list[str]]:
    """复核五个数门槛；返回 (是否通过, 未达标说明列表)。

    证据定位率单独处理：它是确定性校验，只要不是 1.00 就判为实现 bug，
    错误文案与「模型精度未达标」明确区分，便于值班人按类别处置。
    """
    limits = dict(DEFAULT_THRESHOLDS)
    if thresholds:
        limits.update(thresholds)
    metrics = report.get("metrics", {})
    failures: list[str] = []

    for name in ("precision", "recall", "abstention_rate", "basis_accuracy"):
        value = float(metrics.get(name, 0.0))
        limit = float(limits[name])
        if value + 1e-12 < limit:
            failures.append(
                f"{METRIC_LABELS[name]}未达标：实测 {value:.6f}，阈值 {limit:.2f}"
            )

    evidence = float(metrics.get("evidence_localization_rate", 0.0))
    if evidence < 1.0 - 1e-12:
        failures.append(
            f"证据定位率 evidence_localization_rate 实测 {evidence:.6f} 低于 1.00："
            "这是实现 bug（excerpt 必须是原文行的连续子串），不是模型精度问题，"
            "请修复证据定位后重跑"
        )
    return (not failures), failures


def _attribution(
    false_positives: list[dict], false_negatives: list[dict]
) -> dict:
    """按规则 ID 统计误判漏判，并给出最差三条规则及其依据条款。"""
    by_rule: dict[str, dict] = {}
    for rule in RULES:
        by_rule[rule.rule_id] = {
            "rule_id": rule.rule_id,
            "fp": 0,
            "fn": 0,
            "basis_file": rule.basis_file,
            "basis_clause": rule.basis_clause,
            "basis_text": rule.basis_text,
        }
    for detail in false_positives:
        rule_id = detail.get("rule_id", "C1")
        bucket = by_rule.setdefault(
            rule_id,
            {"rule_id": rule_id, "fp": 0, "fn": 0, "basis_file": "", "basis_clause": "", "basis_text": ""},
        )
        bucket["fp"] += 1
    for detail in false_negatives:
        rule_id = detail.get("rule_id", "C1")
        bucket = by_rule.setdefault(
            rule_id,
            {"rule_id": rule_id, "fp": 0, "fn": 0, "basis_file": "", "basis_clause": "", "basis_text": ""},
        )
        bucket["fn"] += 1

    ranked = sorted(by_rule.values(), key=lambda row: (-(row["fp"] + row["fn"]), row["rule_id"]))
    # 先列实际有误判/漏判的规则；没有错误的规则不冒充「最差」，余下名额列
    # spec.md 已定义但本轮未落盘/只出候选的高关注规则，并明确标注无实测统计。
    worst = [dict(row) for row in ranked if (row["fp"] + row["fn"]) > 0][:3]
    # 规则表当前只落盘 C1；另两条列的是 spec.md 已定义但尚未落盘的关注规则，
    # 其误判/漏判统计为 0 且不计入分母。这里如实标注，不假装已有全规则统计。
    known_gaps = [
        {
            "rule_id": "C2",
            "fp": 0,
            "fn": 0,
            "basis_file": get_rule("C1").basis_file,
            "basis_clause": "第十五条（一）3",
            "basis_text": "《医疗机构处方审核规范》国卫办医发〔2018〕14号 第十五条（一）3",
            "note": "跨机构剂量冲突，尚未落盘；无实际误判统计",
        },
        {
            "rule_id": "S5b",
            "fp": 0,
            "fn": 0,
            "basis_file": get_rule("C1").basis_file,
            "basis_clause": "第六条",
            "basis_text": "《医疗机构处方审核规范》国卫办医发〔2018〕14号 第六条",
            "note": "相互作用，列入判不了清单，须人工审核；无实际误判统计",
        },
    ]
    for gap in known_gaps:
        if len(worst) >= 3:
            break
        worst.append(gap)
    return {
        "by_rule": ranked,
        "worst_three": worst[:3],
        "note": (
            "统计只覆盖已落盘规则的实测误判/漏判；未落盘规则按 spec.md 的依据条款列出，"
            "误判与漏判计数为 0，不计入五个数分母。本任务不改规则表。"
        ),
    }


def evaluate_gold(
    gold_dir: Path | str | None = None,
    out_dir: Path | str | None = None,
) -> dict:
    """在金标准上跑判定内核，落盘 reports/ 并返回报告 dict。

    同夹具两次调用得到同一组数字：不读时钟、不读环境、不引入随机；报告按
    ``sort_keys=True`` 序列化，便于逐字节比对。
    """
    cases, lines = load_gold(gold_dir)
    reports = Path(out_dir) if out_dir is not None else DEFAULT_REPORTS_DIR

    counts = {
        "cases": len(cases),
        "adjudications": sum(len(case["input"]["entries"]) for case in cases),
        "positives": 0,
        "negatives": 0,
        "tp": 0,
        "fp": 0,
        "fn": 0,
        "tn": 0,
        "findings": 0,
        "evidence_refs": 0,
        "abstention_required": 0,
        "abstention_correct": 0,
        "fixture_evidence_total": 0,
        "fixture_evidence_valid": 0,
        "seeds": 0,
    }
    false_positives: list[dict] = []
    false_negatives: list[dict] = []
    per_case_rows: list[dict] = []
    seed_rows: list[dict] = []
    basis_correct = 0
    evidence_valid = 0

    for case in cases:
        verdict = case["expected_verdict"]
        expected_flagged = verdict == "flagged"
        if expected_flagged:
            counts["positives"] += 1
        else:
            counts["negatives"] += 1
        if verdict in ABSTAIN_VERDICTS:
            counts["abstention_required"] += 1

        batch = batch_from_case(case, lines)
        findings = evaluate_findings(batch)
        engine_flagged = bool(findings)
        counts["findings"] += len(findings)

        case_basis_ok = True
        case_evidence_ok = True
        for finding in findings:
            case_basis_ok = case_basis_ok and _basis_matches(finding, case["expected_basis"])
            for ref in finding.evidence_refs:
                counts["evidence_refs"] += 1
                if batch.index.has(ref.source, ref.line_no):
                    raw = batch.index.raw_line(ref.source, ref.line_no)
                    ok = verify_excerpt(raw, ref.excerpt)
                else:
                    ok = False
                if ok:
                    evidence_valid += 1
                else:
                    case_evidence_ok = False
        if findings and case_basis_ok:
            basis_correct += len(findings)

        for ev in case["expected_evidence"]:
            counts["fixture_evidence_total"] += 1
            raw = lines.get(ev["source"], {}).get(str(ev["line_no"]))
            if raw is not None and ev["excerpt"] in raw:
                counts["fixture_evidence_valid"] += 1

        if expected_flagged and engine_flagged:
            outcome = "TP"
            counts["tp"] += 1
        elif expected_flagged and not engine_flagged:
            outcome = "FN"
            counts["fn"] += 1
            false_negatives.append(_detail(case, findings, True))
        elif not expected_flagged and engine_flagged:
            outcome = "FP"
            counts["fp"] += 1
            false_positives.append(_detail(case, findings, False))
        else:
            outcome = "TN"
            counts["tn"] += 1
        if verdict in ABSTAIN_VERDICTS and not engine_flagged:
            counts["abstention_correct"] += 1

        actual_basis = (
            "；".join(_basis_label(_finding_basis(f)) for f in findings)
            if findings
            else "无（规则未命中）"
        )
        per_case_rows.append(
            {
                "case_id": case["case_id"],
                "expected_verdict": verdict,
                "actual_verdict": "flagged" if engine_flagged else "cleared",
                "is_negative": "是" if case["is_negative"] else "否",
                "intent": case.get("intent", ""),
                "outcome": outcome,
                "finding_count": len(findings),
                "expected_basis": _basis_label(case["expected_basis"]),
                "actual_basis": actual_basis,
                "basis_ok": "是" if case_basis_ok else "否",
                "evidence_ok": "是" if case_evidence_ok else "否",
                "evidence_refs": sum(len(f.evidence_refs) for f in findings),
                "negative_reason": case.get("negative_reason", ""),
            }
        )
        if case["case_id"].startswith("SEED-"):
            counts["seeds"] += 1
            seed_rows.append(
                {
                    "case_id": case["case_id"],
                    "seed_case_id": case["input"].get("seed_original", {}).get("case_id", ""),
                    "gold_case_id": case["case_id"],
                    "seed_expect_block": json.dumps(
                        case["input"].get("seed_expect", {}), ensure_ascii=False, sort_keys=True
                    ),
                    "seed_basis": case["input"].get("seed_basis", ""),
                    "gold_expected_verdict": verdict,
                    "engine_findings": len(findings),
                    "coverage_gap": COVERAGE_GAP,
                }
            )

    metrics = {
        "precision": _ratio(counts["tp"], counts["tp"] + counts["fp"]),
        "recall": _ratio(counts["tp"], counts["tp"] + counts["fn"]),
        "abstention_rate": _ratio(counts["abstention_correct"], counts["abstention_required"]),
        "basis_accuracy": _ratio(basis_correct, counts["findings"]),
        "evidence_localization_rate": _ratio(evidence_valid, counts["evidence_refs"]),
    }
    report: dict[str, Any] = {
        "ruleset": {
            "version": RULESET_VERSION,
            "fingerprint": ruleset_fingerprint(),
            "rule_ids": [rule.rule_id for rule in RULES],
        },
        "metrics": metrics,
        "thresholds": dict(DEFAULT_THRESHOLDS),
        "counts": counts,
        "false_positives": false_positives,
        "false_negatives": false_negatives,
        "attribution": _attribution(false_positives, false_negatives),
        "seed_parity": {"seeds": len(seed_rows), "coverage_gap": COVERAGE_GAP, "rows": seed_rows},
        "evaluation_protocol": (
            "内核自动决策为二值：有 finding 记 flagged，无 finding 记 cleared。"
            "人工 cleared/undecidable/out_of_scope 三态均按不得自动命中对拍；"
            "后两类另计入拒判率分母。依据正确率按全部命中 finding 统计，"
            "证据定位率按全部 finding 的 evidence_refs 统计。"
        ),
    }
    passed, failures = gate(report)
    report["gate"] = {"passed": passed, "failures": failures}

    _write_reports(reports, report, per_case_rows, seed_rows)
    return report


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _write_reports(reports: Path, report: dict, per_case_rows: list[dict], seed_rows: list[dict]) -> None:
    reports.mkdir(parents=True, exist_ok=True)
    (reports / "gold-matrix.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    _write_csv(
        reports / "gold-matrix.csv",
        [
            "case_id", "expected_verdict", "actual_verdict", "is_negative", "intent", "outcome",
            "finding_count", "expected_basis", "actual_basis", "basis_ok", "evidence_ok",
            "evidence_refs", "negative_reason",
        ],
        per_case_rows,
    )
    _write_csv(
        reports / "seed-parity.csv",
        [
            "seed_case_id", "gold_case_id", "seed_expect_block", "seed_basis",
            "gold_expected_verdict", "engine_findings", "coverage_gap",
        ],
        seed_rows,
    )
    (reports / "gold-matrix.md").write_text(_render_markdown(report), encoding="utf-8")


def _render_markdown(report: dict) -> str:
    metrics = report["metrics"]
    thresholds = report["thresholds"]
    counts = report["counts"]
    gate_result = report["gate"]
    lines: list[str] = [
        "# 金标准混淆矩阵与归因报告",
        "",
        "本报告由 `evaluate_gold()` 在 `tests/gold/` 人工标注集上跑 "
        "`rxrec.rules.engine.evaluate_findings` 生成，数字与 "
        "`gold-matrix.json` / `gold-matrix.csv` 一致。本任务不改规则表。",
        "",
        "## 五个数与门槛",
        "",
        "| 指标 | 实测 | 门槛 | 结论 |",
        "| --- | --- | --- | --- |",
    ]
    for name in METRIC_NAMES:
        label = METRIC_LABELS[name]
        value = metrics[name]
        limit = thresholds[name] if name != "evidence_localization_rate" else 1.00
        ok = value >= limit - 1e-12
        lines.append(f"| {label} | {value:.6f} | {limit:.2f} | {'通过' if ok else '未达标'} |")
    lines += [
        "",
        "证据定位率门槛 0.99，且按确定性校验要求 1.00；低于 1.00 判为实现 bug，"
        "与模型精度未达标分开报。",
        "",
        f"门禁结论：{'通过' if gate_result['passed'] else '未通过'}。",
        "",
        "## 混淆与基数",
        "",
        f"- 用例 {counts['cases']} 例，entry 级判定 {counts['adjudications']} 条；"
        f"正样本 {counts['positives']} 例，负样本 {counts['negatives']} 例。",
        f"- TP={counts['tp']}，FP={counts['fp']}，FN={counts['fn']}，TN={counts['tn']}。",
        f"- 命中 finding {counts['findings']} 条，证据引用 {counts['evidence_refs']} 条；"
        f"夹具期望证据 {counts['fixture_evidence_total']} 条，子串校验通过 "
        f"{counts['fixture_evidence_valid']} 条。",
        f"- 应拒判 {counts['abstention_required']} 例，正确拒判 {counts['abstention_correct']} 例。",
        "",
        "评测口径：" + report["evaluation_protocol"],
        "",
    ]
    if gate_result["failures"]:
        lines += ["## 未达标项", ""]
        lines += [f"- {failure}" for failure in gate_result["failures"]]
        lines.append("")

    lines += ["## 误判明细", ""]
    if report["false_positives"]:
        lines += [
            "| case_id | 期望判定 | 实际判定 | 期望依据 | 实际依据 | 差异原因 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for d in report["false_positives"]:
            lines.append(
                f"| {d['case_id']} | {d['expected_verdict']} | {d['actual_verdict']} | "
                f"{d['expected_basis']} | {d['actual_basis']} | {d['difference_reason']} |"
            )
    else:
        lines.append("无误判。")
    lines += ["", "## 漏判明细", ""]
    if report["false_negatives"]:
        lines += [
            "| case_id | 期望判定 | 实际判定 | 期望依据 | 实际依据 | 差异原因 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for d in report["false_negatives"]:
            lines.append(
                f"| {d['case_id']} | {d['expected_verdict']} | {d['actual_verdict']} | "
                f"{d['expected_basis']} | {d['actual_basis']} | {d['difference_reason']} |"
            )
    else:
        lines.append("无漏判。")

    lines += ["", "## 按规则 ID 归因", ""]
    for row in report["attribution"]["by_rule"]:
        lines.append(
            f"- {row['rule_id']}：误判 {row['fp']} 条，漏判 {row['fn']} 条；"
            f"依据 {row['basis_text']}（{row['basis_file']}）"
        )
    lines += ["", "### 最差三条规则及依据条款", ""]
    for rank, row in enumerate(report["attribution"]["worst_three"], start=1):
        lines.append(
            f"{rank}. {row['rule_id']}：{row['basis_text']}；"
            f"误判 {row['fp']} / 漏判 {row['fn']}"
            + (f"；{row['note']}" if row.get("note") else "")
        )
    lines += ["", report["attribution"]["note"], ""]

    lines += [
        "## 官方种子对拍与覆盖缺口",
        "",
        f"`reports/seed-parity.csv` 对拍 {report['seed_parity']['seeds']} 条官方种子。",
        COVERAGE_GAP,
        "",
    ]
    return "\n".join(lines)


@click.command("verify")
@click.option(
    "--gold",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="金标准目录（缺省 tests/gold）",
)
@click.option(
    "--out",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="报告输出目录（缺省 reports）",
)
def verify_command(gold: Path | None, out: Path | None) -> None:
    """在金标准上复核五个数门槛；低于门槛即非零退出。"""
    report = evaluate_gold(gold_dir=gold, out_dir=out)
    passed, failures = gate(report)
    if not passed:
        for failure in failures:
            click.echo(f"verify 未通过：{failure}", err=True)
        raise SystemExit(1)
    metrics = report["metrics"]
    click.echo(
        "verify 通过："
        f"precision={metrics['precision']:.6f} recall={metrics['recall']:.6f} "
        f"拒判率={metrics['abstention_rate']:.6f} "
        f"依据正确率={metrics['basis_accuracy']:.6f} "
        f"证据定位率={metrics['evidence_localization_rate']:.6f}"
    )


__all__ = [
    "DEFAULT_THRESHOLDS",
    "METRIC_NAMES",
    "COVERAGE_GAP",
    "load_gold",
    "batch_from_case",
    "gate",
    "evaluate_gold",
    "verify_command",
]
