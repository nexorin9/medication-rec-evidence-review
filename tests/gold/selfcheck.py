"""金标准夹具独立自检：人工标注集的基数、占比、契约与证据子串。

用法（在 PROJECT_ROOT 下）：

    python tests/gold/selfcheck.py

任一项不满足即非零退出；全部通过打印 cases=60 negatives>=30 的可核对数字。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import jsonschema

GOLD_DIR = Path(__file__).resolve().parent
CASES_FILE = GOLD_DIR / "cases.json"
SCHEMA_FILE = GOLD_DIR / "schema.json"

FORBIDDEN_MARKERS = {"generated_by", "generator", "auto_generated", "synthetic"}


def _walk_keys(node):
    if isinstance(node, dict):
        for key, value in node.items():
            yield key
            yield from _walk_keys(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk_keys(value)


def selfcheck() -> list[str]:
    failures: list[str] = []
    payload = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    try:
        jsonschema.validate(payload, schema)
    except jsonschema.ValidationError as exc:
        failures.append(f"schema 校验失败：{exc.message}")
        return failures

    cases = payload["cases"]
    lines = payload["lines"]
    negatives = [case for case in cases if case["is_negative"]]
    adjudications = sum(len(case["input"]["entries"]) for case in cases)

    if len(cases) < 60:
        failures.append(f"样例数 {len(cases)} < 60")
    if len(negatives) < 30:
        failures.append(f"负样本数 {len(negatives)} < 30")
    elif len(negatives) / len(cases) < 0.5:
        failures.append(f"负样本占比 {len(negatives) / len(cases):.3f} < 0.5")
    if adjudications < 180:
        failures.append(f"判定数 {adjudications} < 180")

    seeds = [case for case in cases if case["case_id"].startswith("SEED-")]
    if len(seeds) != 10:
        failures.append(f"官方种子 {len(seeds)} 例，期望 10 例")

    hit_keys = set(_walk_keys(payload)) & FORBIDDEN_MARKERS
    if hit_keys:
        failures.append(f"出现生成器自产标记：{sorted(hit_keys)}")
    for case in cases:
        if case.get("provenance") != "人工标注":
            failures.append(f"{case['case_id']} provenance 不是人工标注")

    for case in cases:
        for entry in case["input"]["entries"]:
            ref = entry["source_ref"]
            raw = lines.get(ref["file"], {}).get(str(ref["line_no"]))
            if raw is None:
                failures.append(f"{case['case_id']} 原文行缺失：{ref['file']}:{ref['line_no']}")
                continue
            if entry["raw_text"] != raw:
                failures.append(f"{case['case_id']} raw_text 与原文行不一致：{ref['file']}:{ref['line_no']}")
        for ev in case["expected_evidence"]:
            raw = lines.get(ev["source"], {}).get(str(ev["line_no"]))
            if raw is None:
                failures.append(f"{case['case_id']} 期望证据原文行缺失：{ev['source']}:{ev['line_no']}")
            elif ev["excerpt"] not in raw:
                failures.append(f"{case['case_id']} 期望证据摘录不是原文行子串：{ev['source']}:{ev['line_no']}")
    return failures


def main() -> int:
    failures = selfcheck()
    payload = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    cases = payload["cases"]
    negatives = sum(1 for case in cases if case["is_negative"])
    ratio = negatives / len(cases) if cases else 0.0
    adjudications = sum(len(case["input"]["entries"]) for case in cases)
    print(f"cases={len(cases)} negatives={negatives} ({ratio:.1%} >= 50%) adjudications={adjudications}")
    for failure in failures:
        print(f"FAIL {failure}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
