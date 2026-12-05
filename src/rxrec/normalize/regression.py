"""归一回归与「归一+规则 / 规则-only 基线」可复算对照。

* ``evaluate_normalization`` —— 归一层独立评测（解析成功率、判不出率、字段准确率），
  与判定层混淆矩阵分开出数；
* ``load_gold_cases`` —— **优先**读 ``tests/gold/``（另一 agent 产出的标注集）；
  目录不存在或没有可用用例时，退回 ``tests/samples/`` 形态的最小夹具，
  保证任何时候都能复算；
* ``build_comparison`` / ``write_reports`` —— 两组对照表落
  ``reports/normalize-vs-baseline.csv`` 与 ``.md``，不含时间戳，
  同夹具两次跑出逐字节相同的报告。

对照表口径：每行「差值 = 命中数 − 误判数 − 漏判数」（该组净得分）；
跨组别差值在结论段逐规则列出。命中数只计真命中，误判 = 不该命中却命中，
漏判 = 应命中却没命中；差值为 0 的行一律保留。
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rxrec.adapters.base import BatchParseResult, MedicationEntry, SourceRef
from rxrec.normalize.ambiguity import detect_ambiguity, evaluate_dose_conflict_candidates
from rxrec.normalize.schema import NormalizedEntry, NormalizeFailure, normalize_entry, validate
from rxrec.rules.engine import evaluate_findings

PROJECT_ROOT = Path(__file__).resolve().parents[3]
GOLD_DIR = PROJECT_ROOT / "tests" / "gold"
REPORTS_DIR = PROJECT_ROOT / "reports"
CSV_NAME = "normalize-vs-baseline.csv"
MD_NAME = "normalize-vs-baseline.md"

#: 对照表固定列（顺序即落盘顺序）
CSV_COLUMNS: tuple[str, ...] = ("规则ID", "组别", "命中数", "误判数", "漏判数", "差值")
#: 参与对照的规则与组别（顺序稳定）
RULES: tuple[str, ...] = ("C1", "C2", "S3")
GROUP_NORMALIZED = "归一+规则"
GROUP_BASELINE = "规则-only基线"
GROUPS: tuple[str, ...] = (GROUP_NORMALIZED, GROUP_BASELINE)

_RULE_ID = re.compile(r"\b([A-Z]\d+)\b")
_ENTRY_FIELDS = {name for name in MedicationEntry.__dataclass_fields__}


@dataclass(frozen=True)
class GoldCase:
    """一条事件级夹具：条目 + 应命中规则 + 预期判定态。"""

    case_id: str
    entries: tuple[MedicationEntry, ...]
    expected_rules: tuple[str, ...]
    expected_verdict: str
    is_negative: bool
    origin: str


@dataclass(frozen=True)
class ComparisonRow:
    """对照表一行：规则 / 组别 / 命中 / 误判 / 漏判 / 差值。"""

    rule_id: str
    group: str
    hits: int
    false_positives: int
    misses: int
    diff: int

    def as_tuple(self) -> tuple[str, str, int, int, int, int]:
        return (self.rule_id, self.group, self.hits, self.false_positives, self.misses, self.diff)


def _entry_from_payload(payload: dict[str, Any], *, default_line: int) -> MedicationEntry:
    """把 JSON 条目映射成 MedicationEntry；字段缺失留空，由下游校验负责失败。"""
    values: dict[str, Any] = {}
    for key, value in payload.items():
        if key not in _ENTRY_FIELDS:
            continue
        if key == "source_ref":
            continue
        values[key] = "" if value is None else str(value)
    raw_ref = payload.get("source_ref") or {}
    if isinstance(raw_ref, dict):
        source = str(raw_ref.get("file") or raw_ref.get("source") or "")
        line_no = int(raw_ref.get("line_no") or default_line)
    else:
        source, line_no = "", default_line
    values["source_ref"] = SourceRef(file=source, line_no=line_no)
    return MedicationEntry(**values)


def _entries_from_input(payload: Any) -> tuple[MedicationEntry, ...]:
    if isinstance(payload, str):
        entry = MedicationEntry(
            raw_text=payload,
            source_ref=SourceRef(file="gold_case.txt", line_no=1),
        )
        return (entry,)
    if isinstance(payload, dict):
        payload = payload.get("entries", payload.get("inputs", payload))
    if isinstance(payload, dict):
        payload = [payload]
    if not isinstance(payload, list):
        return ()
    entries: list[MedicationEntry] = []
    for index, item in enumerate(payload, start=1):
        if isinstance(item, MedicationEntry):
            entries.append(item)
        elif isinstance(item, dict):
            entries.append(_entry_from_payload(item, default_line=index))
    return tuple(entries)


def _rule_ids(value: Any) -> tuple[str, ...]:
    if isinstance(value, (list, tuple)):
        parts = [str(item) for item in value]
    else:
        parts = [str(value or "")]
    found: list[str] = []
    for part in parts:
        for rule_id in _RULE_ID.findall(part):
            if rule_id not in found:
                found.append(rule_id)
    return tuple(found)


def _case_from_payload(payload: dict[str, Any], *, index: int, origin: str) -> GoldCase:
    case_id = str(payload.get("case_id") or payload.get("id") or f"G-{index:03d}")
    verdict = str(payload.get("expected_verdict") or "flagged")
    explicit = payload.get("expected_rules")
    if explicit is not None:
        expected = _rule_ids(explicit)
    elif verdict in ("flagged", "undecidable"):
        expected = _rule_ids(payload.get("expected_basis") or payload.get("expected_rule") or "")
        # 仅「intent=ambiguous 且判不出」的夹具按 S3（表述含糊/成分歧义）候选计分；
        # 材料缺失、院内协定方无依据等判不出不冒充表述歧义。
        if verdict == "undecidable" and not expected and "ambig" in str(payload.get("intent", "")).lower():
            expected = ("S3",)
    else:
        expected = ()
    is_negative = bool(
        payload.get("is_negative", verdict not in ("flagged", "undecidable"))
    )
    return GoldCase(
        case_id=case_id,
        entries=_entries_from_input(payload.get("input")),
        expected_rules=expected,
        expected_verdict=verdict,
        is_negative=is_negative,
        origin=origin,
    )


def _sample_entry(
    *,
    index: int,
    org: str,
    file: str,
    line: int,
    generic: str,
    drug: str,
    dose: str,
    unit: str,
    freq: str,
    days: str,
    raw: str = "",
) -> MedicationEntry:
    """按 tests/samples/ 的真实字段形态造一条可复算夹具。"""
    raw_text = raw or f"{index} | {drug} | {generic} | {dose}{unit} | {freq} | {days}"
    return MedicationEntry(
        drug_name=drug,
        generic_name=generic,
        dose_value=dose,
        dose_unit=unit,
        freq_code=freq,
        days=days,
        source_org_code=org,
        source_type="external_rx_file" if org != "LOCAL" else "local_order_file",
        raw_text=raw_text,
        source_ref=SourceRef(file=file, line_no=line),
    )


def fallback_cases() -> list[GoldCase]:
    """tests/gold/ 暂缺时的最小可复算夹具（源自 tests/samples/ 的字段形态）。"""
    ext_file, local_file = "外院处方_脱敏样例.xlsx", "本院医嘱导出.csv"
    amox_ext = _sample_entry(
        index=1, org="EXT-037", file=ext_file, line=6,
        generic="阿莫西林", drug="阿莫仙胶囊", dose="0.5", unit="g", freq="bid", days="7",
    )
    amox_local_same = _sample_entry(
        index=1, org="LOCAL", file=local_file, line=2,
        generic="阿莫西林", drug="阿莫西林胶囊", dose="0.5", unit="g", freq="bid", days="7",
    )
    amox_local_low = _sample_entry(
        index=2, org="LOCAL", file=local_file, line=3,
        generic="阿莫西林", drug="阿莫西林胶囊", dose="0.25", unit="g", freq="qd", days="7",
    )
    amox_local_equiv = _sample_entry(
        index=3, org="LOCAL", file=local_file, line=4,
        generic="阿莫西林", drug="阿莫西林胶囊", dose="500", unit="mg", freq="bid", days="7",
    )
    insulin = _sample_entry(
        index=4, org="EXT-037", file=ext_file, line=7,
        generic="胰岛素", drug="胰岛素注射液", dose="10", unit="IU", freq="qd", days="7",
    )
    free_text = _sample_entry(
        index=5, org="EXT-037", file=ext_file, line=8,
        generic="阿莫西林", drug="阿莫西林胶囊", dose="", unit="", freq="", days="",
        raw="5 | 阿莫西林胶囊 | 阿莫西林 | 每次半片 qd 半月",
    )
    single = _sample_entry(
        index=6, org="EXT-037", file=ext_file, line=9,
        generic="二甲双胍", drug="盐酸二甲双胍片", dose="0.5", unit="g", freq="tid", days="单次",
    )
    same_org = _sample_entry(
        index=7, org="LOCAL", file=local_file, line=5,
        generic="瑞舒伐他汀", drug="瑞舒伐他汀钙片", dose="10", unit="mg", freq="qn", days="30",
    )
    return [
        GoldCase("FB-C1-01", (amox_ext, amox_local_same), ("C1",), "flagged", False, "samples"),
        GoldCase("FB-C1-02", (same_org,), (), "cleared", True, "samples"),
        GoldCase("FB-C2-01", (amox_ext, amox_local_low), ("C1", "C2"), "flagged", False, "samples"),
        GoldCase("FB-C2-02", (amox_ext, amox_local_equiv), ("C1",), "cleared", True, "samples"),
        GoldCase("FB-S3-01", (insulin,), ("S3",), "undecidable", False, "samples"),
        GoldCase("FB-S3-02", (free_text,), ("S3",), "undecidable", False, "samples"),
        GoldCase("FB-NEG-01", (amox_ext,), (), "cleared", True, "samples"),
        GoldCase("FB-NEG-02", (single,), (), "out_of_scope", True, "samples"),
    ]


def load_gold_cases(gold_dir: str | Path | None = None) -> list[GoldCase]:
    """优先读 tests/gold/；没有可用夹具时退回 samples 形态的最小夹具。"""
    root = Path(gold_dir) if gold_dir is not None else GOLD_DIR
    payloads: list[dict[str, Any]] = []
    if root.is_dir():
        files = sorted([*root.glob("*.jsonl"), *root.glob("*.json")])
        for path in files:
            text = path.read_text(encoding="utf-8-sig")
            if path.suffix == ".jsonl":
                payloads.extend(
                    json.loads(line) for line in text.splitlines() if line.strip()
                )
            else:
                data = json.loads(text)
                if isinstance(data, list):
                    payloads.extend(data)
                elif isinstance(data, dict):
                    if isinstance(data.get("cases"), list):
                        payloads.extend(data["cases"])
                    elif all(isinstance(value, dict) for value in data.values()):
                        payloads.extend(data.values())
                    else:
                        payloads.append(data)
    cases = [
        _case_from_payload(payload, index=index, origin="gold")
        for index, payload in enumerate(payloads, start=1)
        if isinstance(payload, dict)
    ]
    if not cases:
        return fallback_cases()
    return sorted(cases, key=lambda case: case.case_id)


def _batch(entries: tuple[MedicationEntry, ...]) -> BatchParseResult:
    batch = BatchParseResult()
    for entry in entries:
        batch.entries.append(entry)
        batch.index.add(entry.source_ref.file, entry.source_ref.line_no, entry.raw_text)
    return batch


def _normalized(case: GoldCase) -> list[NormalizedEntry]:
    results = [normalize_entry(entry) for entry in case.entries]
    return [item for item in results if isinstance(item, NormalizedEntry)]


def _hits_for_case(case: GoldCase, group: str) -> set[str]:
    """一组对一条夹具命中了哪些规则（只认 basis_rule_id 对应的算子）。"""
    hits: set[str] = set()
    if evaluate_findings(_batch(case.entries)):
        hits.add("C1")
    if group == GROUP_BASELINE:
        return hits  # 基线只有规则表里的 C1，无归一、无 C2/S3 算子

    normalized = _normalized(case)
    if normalized and evaluate_dose_conflict_candidates(normalized):
        hits.add("C2")
    for entry in normalized:
        status, _reason = detect_ambiguity(entry)
        if status == "ambiguous":
            hits.add("S3")
            break
    return hits


def build_comparison(cases: list[GoldCase]) -> list[ComparisonRow]:
    """对同一份夹具跑两组，产出固定顺序的对照表行。"""
    actual: dict[str, dict[str, set[str]]] = {
        group: {rule: set() for rule in RULES} for group in GROUPS
    }
    for case in cases:
        for group in GROUPS:
            hits = _hits_for_case(case, group)
            for rule in RULES:
                if rule in hits:
                    actual[group][rule].add(case.case_id)

    rows: list[ComparisonRow] = []
    for rule in RULES:
        expected = {case.case_id for case in cases if rule in case.expected_rules}
        for group in GROUPS:
            hit_ids = actual[group][rule]
            true_hits = hit_ids & expected
            false_positives = hit_ids - expected
            misses = expected - hit_ids
            rows.append(
                ComparisonRow(
                    rule_id=rule,
                    group=group,
                    hits=len(true_hits),
                    false_positives=len(false_positives),
                    misses=len(misses),
                    diff=len(true_hits) - len(false_positives) - len(misses),
                )
            )
    return rows


def evaluate_normalization(entries: list[Any]) -> dict[str, object]:
    """归一层独立评测，与判定层混淆矩阵分开出数。

    字段准确率：条目带 ``expected_fields``（字典字段）时按期望字段逐项比对；
    否则按归一后条目通过 ``validate`` 的自洽比例计。判不出计失败，绝不填默认值。
    """
    total = len(entries)
    success = 0
    failed = 0
    field_correct = 0
    field_total = 0
    for item in entries:
        normalized = normalize_entry(item)
        if isinstance(normalized, NormalizeFailure):
            failed += 1
            continue
        success += 1
        expected: dict[str, Any] = {}
        if isinstance(item, dict):
            raw_expected = item.get("expected_fields")
            if isinstance(raw_expected, dict):
                expected = raw_expected
        else:
            raw_expected = getattr(item, "expected_fields", None)
            if isinstance(raw_expected, dict):
                expected = raw_expected
        if expected:
            values = normalized.as_dict()
            for field_name, wanted in expected.items():
                field_total += 1
                if values.get(field_name) == wanted:
                    field_correct += 1
        else:
            field_total += 1
            if not validate(normalized):
                field_correct += 1
    return {
        "parse_success_rate": (success / total) if total else 0.0,
        "undecidable_rate": (failed / total) if total else 0.0,
        "field_accuracy": (field_correct / field_total) if field_total else 0.0,
        "total": total,
        "success": success,
        "failed": failed,
    }


def render_csv(rows: list[ComparisonRow]) -> str:
    """固定列、固定顺序、固定换行，保证同输入逐字节一致。"""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        writer.writerow(row.as_tuple())
    return buffer.getvalue()


_RULE_LABELS: dict[str, str] = {
    "C1": "跨机构重复给药（规则表内已自带最小成分归一）",
    "C2": "跨机构剂量冲突（0.5g 与 500mg 等价写法不报，真实差异才报候选）",
    "S3": "表述含糊与成分歧义（needs_context 片剂分数、同名多编码、成分待核）",
}


def build_conclusion(rows: list[ComparisonRow], cases: list[GoldCase]) -> str:
    """结论段：按实测数值说明多认出哪几类、新增误判多少，不回避新增误判。"""
    by_key = {(row.rule_id, row.group): row for row in rows}
    source = "tests/gold/ 标注集" if any(case.origin == "gold" for case in cases) else "tests/samples/ 形态最小夹具"
    lines = [
        "## 结论",
        "",
        f"本次对照使用 {source}，共 {len(cases)} 例事件级夹具。"
        "命中数只计真命中；误判 = 不该命中却命中；漏判 = 应命中却没命中。"
        "预期命中按 expected_basis.rule_id 取；intent=ambiguous 且判不出的夹具按 S3 候选计分。",
        "",
    ]
    gained: list[str] = []
    for rule_id in RULES:
        norm = by_key[(rule_id, GROUP_NORMALIZED)]
        base = by_key[(rule_id, GROUP_BASELINE)]
        expected_count = sum(1 for case in cases if rule_id in case.expected_rules)
        delta_hits = norm.hits - base.hits
        if delta_hits > 0:
            gained.append(rule_id)
        if expected_count == 0:
            lines.append(
                f"- {rule_id}：标注集未设预期命中（0 例），两组命中均为 0、差值为 0；"
                f"本轮不据此判定归一在该规则上的增益。"
            )
        else:
            lines.append(
                f"- {rule_id}：预期 {expected_count} 例；归一+规则命中 {norm.hits} / 误判 "
                f"{norm.false_positives} / 漏判 {norm.misses}，规则-only 基线命中 {base.hits} / 误判 "
                f"{base.false_positives} / 漏判 {base.misses}；命中数差 {delta_hits:+d}。"
            )
    lines.append("")
    if gained:
        lines.append(
            "归一相对基线多认出的类别：" + "、".join(
                f"{rule_id}（{_RULE_LABELS[rule_id]}）" for rule_id in gained
            ) + "。"
        )
    else:
        lines.append(
            "本次夹具未观察到归一带来的新增真命中。归一可多认出的类别为 "
            "C2 跨机构剂量冲突与 S3 表述含糊/成分歧义，但本标注集未给出相应预期命中，"
            "故这里不宣称归一增益。"
        )
    norm_fp = sum(row.false_positives for row in rows if row.group == GROUP_NORMALIZED)
    base_fp = sum(row.false_positives for row in rows if row.group == GROUP_BASELINE)
    new_fp = norm_fp - base_fp
    lines.extend(
        [
            "",
            f"误判变化：归一+规则组误判 {norm_fp} 条，规则-only 基线组误判 {base_fp} 条，"
            f"新增误判 {new_fp} 条。"
            + (
                "新增误判不回避：歧义候选虽被计入误判，但仍带 needs_manual_review 标记交药师复核，"
                "不自动确认、不自动写回。"
                if new_fp > 0
                else "本次夹具新增误判 0 条；其余歧义候选仍需人工复核，不能据此认为归一零风险。"
            ),
            "",
        ]
    )
    return "\n".join(lines)


def render_md(
    rows: list[ComparisonRow],
    *,
    cases: list[GoldCase],
    rates: dict[str, object],
    conclusion: str,
) -> str:
    table = ["| " + " | ".join(CSV_COLUMNS) + " |", "|" + "|".join(["---"] * len(CSV_COLUMNS)) + "|"]
    table.extend(
        "| " + " | ".join(str(value) for value in row.as_tuple()) + " |" for row in rows
    )
    source = "tests/gold/ 标注集" if any(case.origin == "gold" for case in cases) else "tests/samples/ 形态最小夹具"
    header = [
        "# 归一 + 规则 与 规则-only 基线对照",
        "",
        f"- 夹具来源：{source}（{len(cases)} 例）",
        f"- 归一独立评测：解析成功率 {rates['parse_success_rate']:.3f}，"
        f"判不出率 {rates['undecidable_rate']:.3f}，字段准确率 {rates['field_accuracy']:.3f}",
        "- 差值口径：命中数 − 误判数 − 漏判数（该组净得分）；差值为 0 的行保留。",
        "- 归一独立评测与判定层混淆矩阵分开出数，不混为一谈。",
        "",
        "## 对照表",
        "",
        *table,
        "",
    ]
    return "\n".join([*header, conclusion])


def write_reports(
    rows: list[ComparisonRow],
    *,
    cases: list[GoldCase],
    rates: dict[str, object],
    out_dir: str | Path | None = None,
) -> tuple[Path, Path]:
    """落 reports/normalize-vs-baseline.csv 与 .md；不含时间戳，可复算。"""
    directory = Path(out_dir) if out_dir is not None else REPORTS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    conclusion = build_conclusion(rows, cases)
    csv_path = directory / CSV_NAME
    md_path = directory / MD_NAME
    csv_path.write_text(render_csv(rows), encoding="utf-8")
    md_path.write_text(
        render_md(rows, cases=cases, rates=rates, conclusion=conclusion),
        encoding="utf-8",
    )
    return csv_path, md_path


def run_full_report(
    *,
    gold_dir: str | Path | None = None,
    out_dir: str | Path | None = None,
) -> dict[str, object]:
    """一次跑完：加载夹具 → 归一评测 → 两组对照 → 落盘。"""
    cases = load_gold_cases(gold_dir)
    all_entries = [entry for case in cases for entry in case.entries]
    rates = evaluate_normalization(list(all_entries))
    rows = build_comparison(cases)
    csv_path, md_path = write_reports(rows, cases=cases, rates=rates, out_dir=out_dir)
    return {
        "cases": cases,
        "rates": rates,
        "rows": rows,
        "csv": csv_path,
        "md": md_path,
    }


__all__ = [
    "PROJECT_ROOT",
    "GOLD_DIR",
    "REPORTS_DIR",
    "CSV_COLUMNS",
    "RULES",
    "GROUPS",
    "GROUP_NORMALIZED",
    "GROUP_BASELINE",
    "GoldCase",
    "ComparisonRow",
    "load_gold_cases",
    "fallback_cases",
    "build_comparison",
    "evaluate_normalization",
    "render_csv",
    "build_conclusion",
    "render_md",
    "write_reports",
    "run_full_report",
]
