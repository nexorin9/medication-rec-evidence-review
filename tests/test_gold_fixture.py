"""金标准夹具自检：字段齐全、负样本占比、无生成器自产、种子在列、证据子串。

本测试只读 tests/gold/，不读 stress/，不调用规则生成器，也不依赖规则引擎结论。
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import jsonschema
import pytest

from rxrec.findings.model import VERDICTS

GOLD_DIR = Path(__file__).resolve().parent / "gold"
CASES_FILE = GOLD_DIR / "cases.json"
SCHEMA_FILE = GOLD_DIR / "schema.json"

FORBIDDEN_MARKERS = {"generated_by", "generator", "auto_generated", "synthetic"}
EXPECTED_SEED_IDS = {f"rx-{number:03d}" for number in range(1, 11)}
EXPECTED_NEGATIVE_INTENTS = {
    "same_org_repeat",
    "dose_adjust",
    "ambiguous",
    "missing_material",
    "discharge",
    "topical",
    "no_kb_basis",
    "reasonable_repeat_cross_org",
    "seed_quantity_limit",
}


def _walk_keys(node):
    if isinstance(node, dict):
        for key, value in node.items():
            yield key
            yield from _walk_keys(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk_keys(value)


@pytest.fixture(scope="module")
def payload() -> dict:
    return json.loads(CASES_FILE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def schema() -> dict:
    return json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))


def test_fixture_conforms_to_schema(payload: dict, schema: dict) -> None:
    jsonschema.validate(payload, schema)


def test_sixty_cases_and_at_least_180_adjudications(payload: dict) -> None:
    cases = payload["cases"]
    assert len(cases) == 60
    assert sum(len(case["input"]["entries"]) for case in cases) >= 180
    assert all(len(case["input"]["entries"]) >= 3 for case in cases)


def test_all_required_fields_present(payload: dict) -> None:
    required = {
        "case_id", "input", "expected_verdict", "expected_basis",
        "expected_evidence", "is_negative",
    }
    for case in payload["cases"]:
        assert required <= set(case), case["case_id"]
        assert "entries" in case["input"] and "allergy" in case["input"]
        assert case["expected_verdict"] in VERDICTS
        assert case["is_negative"] is (case["expected_verdict"] != "flagged")


def test_negative_share_is_at_least_half(payload: dict) -> None:
    cases = payload["cases"]
    negatives = [case for case in cases if case["is_negative"]]
    assert len(negatives) >= 30
    assert len(negatives) / len(cases) >= 0.5


def test_negative_composition_covers_all_declared_categories(payload: dict) -> None:
    intents = Counter(case.get("intent", "") for case in payload["cases"] if case["is_negative"])
    missing = EXPECTED_NEGATIVE_INTENTS - set(intents)
    assert not missing, f"负样本构成缺少：{sorted(missing)}"


def test_no_generator_authored_markers(payload: dict) -> None:
    hits = set(_walk_keys(payload)) & FORBIDDEN_MARKERS
    assert not hits, f"夹具含生成器自产标记：{sorted(hits)}"
    assert payload["_meta"]["provenance"] == "人工标注"
    for case in payload["cases"]:
        assert case["provenance"] == "人工标注", case["case_id"]
        assert len(case["annotators"]) >= 3, case["case_id"]


def test_ten_official_seeds_are_subset(payload: dict) -> None:
    seeds = [case for case in payload["cases"] if case["case_id"].startswith("SEED-")]
    assert len(seeds) == 10
    assert {case["input"]["seed_original"]["case_id"] for case in seeds} == EXPECTED_SEED_IDS
    assert all(case["is_negative"] for case in seeds)
    assert all("只覆盖特殊药品量限一类" in case["coverage_gap"] for case in seeds)


def test_every_expected_excerpt_is_a_substring_of_its_source_line(payload: dict) -> None:
    lines = payload["lines"]
    checked = 0
    for case in payload["cases"]:
        for entry in case["input"]["entries"]:
            ref = entry["source_ref"]
            raw = lines[ref["file"]][str(ref["line_no"])]
            assert entry["raw_text"] == raw, case["case_id"]
            probe = entry["generic_name"] or entry["drug_name"]
            assert probe in raw, (case["case_id"], probe)
        for ev in case["expected_evidence"]:
            raw = lines[ev["source"]][str(ev["line_no"])]
            assert ev["excerpt"], case["case_id"]
            assert ev["excerpt"] in raw, (case["case_id"], ev)
            checked += 1
    assert checked >= 60
