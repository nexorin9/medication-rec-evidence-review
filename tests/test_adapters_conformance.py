"""三路一致性对拍：同一份样例经 A/B/C 三路取数，内部结构逐字段相等。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from rxrec.adapters.base import BatchParseResult, MedicationEntry, SourceRef
from rxrec.adapters.conformance import (
    ANCHOR_CONVENTIONS,
    COMPARED_FIELDS,
    ROUTE_A,
    ROUTE_B,
    ROUTE_C,
    SKIPPED_FIELDS,
    CompareState,
    compare_batches,
    compare_entries,
)
from rxrec.adapters.file_drop import FileDropAdapter, InboxMeta
from rxrec.adapters.his_view import HisViewAdapter
from rxrec.adapters.regional_http import RegionalHttpAdapter

SAMPLE = {
    "drug_code": "XA01",
    "drug_name": "阿莫西林胶囊",
    "generic_name": "阿莫西林",
    "spec": "0.25g",
    "strength": "0.25g",
    "dose_value": "0.5",
    "dose_unit": "g",
    "freq_code": "tid",
    "route": "口服",
    "start_date": "2026-11-18",
    "days": "5",
    "source_org_code": "EXT-037",
    "raw_text": "阿莫西林胶囊 0.25g tid",
}

CSV_HEADERS = [
    "药品编码", "药品名称", "通用名", "规格", "含量", "单次剂量",
    "剂量单位", "频次", "给药途径", "开立时间", "疗程",
]


class FakeResponse:
    status_code = 200

    def __init__(self, payload: object) -> None:
        self._payload = payload

    def json(self) -> object:
        return self._payload


class FakeSession:
    def __init__(self, payload: object) -> None:
        self.payload = payload

    def get(self, _url: str, **_kwargs: object):
        return FakeResponse(self.payload)


def _regional_result() -> BatchParseResult:
    session = FakeSession({"records": [dict(SAMPLE)], "next_from": ""})
    return RegionalHttpAdapter().fetch(
        "PX-1",
        session=session,
        env={"REGIONAL_RECORD_BASE_URL": "https://regional.example.test", "REGIONAL_RECORD_TOKEN": "t"},
    )


def _his_result() -> BatchParseResult:
    conn = sqlite3.connect(":memory:")
    columns = list(SAMPLE)
    conn.execute(f"CREATE TABLE v_medication_order ({', '.join(c + ' TEXT' for c in columns)})")
    conn.execute(
        f"INSERT INTO v_medication_order ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
        tuple(SAMPLE[c] for c in columns),
    )
    conn.execute(
        "CREATE TABLE v_allergy_history (patient_ref TEXT, allergy_text TEXT, source_org_code TEXT, record_no TEXT)"
    )
    conn.commit()
    result = HisViewAdapter().fetch(
        session=conn,
        env={"HIS_DB_DSN": ":memory:", "HIS_DB_USER": "readonly", "HIS_DB_PASSWORD": "pw"},
    )
    conn.close()
    return result


def _file_drop_result(tmp_path: Path) -> BatchParseResult:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    header = ",".join(CSV_HEADERS) + "\n"
    row = ",".join(SAMPLE[name] for name in (
        "drug_code", "drug_name", "generic_name", "spec", "strength", "dose_value",
        "dose_unit", "freq_code", "route", "start_date", "days",
    )) + "\n"
    (inbox / "conformance.csv").write_text(header + row, encoding="utf-8")
    (inbox / "_inbox_meta.json").write_text(
        json.dumps(
            {
                "patient_ref": "PX-1",
                "batch_ref": "B-1",
                "files": {
                    "conformance.csv": {
                        "source_org_code": SAMPLE["source_org_code"],
                        "source_org_name": "外院",
                        "source_type": "external_rx_file",
                    }
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return FileDropAdapter(inbox, InboxMeta.load(inbox)).fetch()


def test_three_state_enum_and_mapped_fields() -> None:
    assert (CompareState.MATCH.value, CompareState.DIFF.value, CompareState.SKIPPED.value) == (
        "Match", "Diff", "Skipped"
    )
    assert len(COMPARED_FIELDS) == 12
    assert set(SKIPPED_FIELDS) == {"source_type", "raw_text", "source_ref"}
    assert ANCHOR_CONVENTIONS == {
        ROUTE_A: "接口记录序号",
        ROUTE_B: "视图结果集序号",
        ROUTE_C: "物理行",
    }


def test_handmade_entries_compare_field_by_field() -> None:
    def make(route: str, line_no: int, file: str) -> MedicationEntry:
        return MedicationEntry(
            drug_code="XA01", drug_name="阿莫西林胶囊", generic_name="阿莫西林",
            spec="0.25g", strength="0.25g", dose_value="0.5", dose_unit="g",
            freq_code="tid", route="口服", start_date="2026-11-18", days="5",
            source_org_code="EXT-037", source_type=route,
            raw_text=f"{route} 原文", source_ref=SourceRef(file=file, line_no=line_no),
        )

    report = compare_entries(
        make(ROUTE_A, 1, ROUTE_A),
        make(ROUTE_B, 2, "v_medication_order"),
        make(ROUTE_C, 3, "conformance.csv"),
    )
    assert report.is_clean
    assert report.matched == list(COMPARED_FIELDS)
    assert report.diffs == []
    assert {s.field for s in report.skipped} == set(SKIPPED_FIELDS)
    assert report.anchor_lines == {ROUTE_A: 1, ROUTE_B: 2, ROUTE_C: 3}
    assert report.anchor_conventions["conformance.csv"] == "物理行"
    assert report.as_dict()["clean"] is True


def test_diff_list_names_route_field_expected_and_actual() -> None:
    a = MedicationEntry(generic_name="阿莫西林", drug_name="阿莫西林胶囊", source_org_code="EXT-037")
    b = MedicationEntry(generic_name="阿莫西林错误", drug_name="阿莫西林胶囊", source_org_code="EXT-037")
    c = MedicationEntry(generic_name="阿莫西林", drug_name="阿莫西林胶囊", source_org_code="EXT-037")

    report = compare_entries(a, b, c)
    assert report.is_clean is False
    lines = report.diff_lines()
    assert len(lines) == 1
    assert "his_view.generic_name" in lines[0]
    assert "期望='阿莫西林'" in lines[0]
    assert "实际='阿莫西林错误'" in lines[0]
    assert "regional_http.generic_name" not in lines[0]  # A 是期望，不重复报
    assert report.as_dict()["diffs"] == lines


def test_real_adapters_produce_identical_structure(tmp_path: Path) -> None:
    a = _regional_result()
    b = _his_result()
    c = _file_drop_result(tmp_path)

    assert len(a.entries) == len(b.entries) == len(c.entries) == 1
    reports = compare_batches(a, b, c)
    assert len(reports) == 1
    assert reports[0].is_clean, reports[0].diff_lines()
    assert reports[0].matched == list(COMPARED_FIELDS)
    assert reports[0].diff_lines() == []
    # 行号锚点按口径映射：三路都为记录序号/结果集序号/物理行的第 1 行
    assert reports[0].anchor_lines == {ROUTE_A: 1, ROUTE_B: 1, ROUTE_C: 2}
    assert reports[0].as_dict()["clean"] is True


def test_compare_batches_rejects_unequal_entry_counts(tmp_path: Path) -> None:
    a = _regional_result()
    b = _his_result()
    c = _file_drop_result(tmp_path)
    c.entries.clear()
    try:
        compare_batches(a, b, c)
    except ValueError as exc:
        assert "三路条目数不等" in str(exc)
        assert "C=0" in str(exc)
    else:
        raise AssertionError("条目数不等时应显式失败")
