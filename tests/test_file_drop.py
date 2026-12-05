"""C 路文件投递测试：多行表头/合并单元格、GB18030 生僻字、转码失败、脏行、行数守恒、

超长字段。全部在临时目录造文件，不动 tests/samples/inbox 现有样例。
"""

from __future__ import annotations

import json
from pathlib import Path

from openpyxl import Workbook

import pytest

from rxrec.adapters.file_drop import (
    TRUNCATION_MARK,
    FileDropAdapter,
    InboxMeta,
    decode_bytes,
)
from rxrec.adapters.base import ParseLevel

HEADER = "药品名称,通用名,规格,给药途径,单次剂量,频次,疗程,开立时间\n"
ROW_1 = "阿莫西林胶囊,阿莫西林,0.25g,口服,0.5g,tid,5,2026-11-18\n"
ROW_2 = "头孢克肟片,头孢克肟,50mg,口服,100mg,bid,7,2026-11-18\n"


def make_inbox(tmp_path: Path, files: dict[str, bytes], meta_files: dict[str, dict[str, str]] | None = None) -> Path:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    for name, payload in files.items():
        (inbox / name).write_bytes(payload)
    (inbox / "_inbox_meta.json").write_text(
        json.dumps(
            {"patient_ref": "PX-TEST", "batch_ref": "B-TEST", "files": meta_files or {}},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return inbox


def test_multirow_header_and_merged_cells(tmp_path: Path) -> None:
    path = tmp_path / "merged.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["机构编码", "EXT-099"])
    sheet.append(["药品名称", "通用名", "规格", "给药途径", "单次剂量", "频次", "疗程", "开立时间"])
    sheet.append(["阿托伐他汀钙片", "阿托伐他汀", "20mg", "口服", "20mg", "qd", "30", "2026-11-18"])
    sheet.append(["瑞舒伐他汀钙片", "瑞舒伐他汀", "10mg", None, "10mg", "qd", "30", "2026-11-18"])
    sheet.merge_cells(start_row=3, start_column=4, end_row=4, end_column=4)
    workbook.save(path)

    inbox = make_inbox(tmp_path, {path.name: path.read_bytes()})
    result = FileDropAdapter(inbox, InboxMeta.load(inbox)).fetch()

    assert len(result.entries) == 2
    first, second = result.entries
    assert first.source_org_code == "EXT-099"  # 从文件头取机构标识
    assert second.route == "口服"  # 合并单元格值回填
    assert second.source_ref.line_no == 4
    assert result.origin_line(1, "route", second.source_ref.line_no) == 3  # 锚点是第 3 行
    assert "给药途径" not in second.raw_text  # 原文只放物理存在的单元格
    assert result.sources[0].physical_rows == 2


def test_gb18030_rare_character_is_preserved(tmp_path: Path) -> None:
    text = HEADER + "𠮷林阿莫西林胶囊,阿莫西林,0.25g,口服,0.5g,tid,5,2026-11-18\n"
    raw = text.encode("gb18030")
    decoded, encoding = decode_bytes(raw, source="rare.csv")
    assert encoding == "gb18030"
    assert "𠮷" in decoded

    inbox = make_inbox(tmp_path, {"rare.csv": raw})
    result = FileDropAdapter(inbox, InboxMeta.load(inbox)).fetch()
    assert "𠮷" in result.entries[0].drug_name
    assert "𠮷" in result.entries[0].raw_text


def test_decode_failure_preserves_rows_and_marks_error(tmp_path: Path) -> None:
    raw = HEADER.encode("utf-8") + b"\xff\xfe\x80\x81\n"
    inbox = make_inbox(tmp_path, {"broken.csv": raw})
    result = FileDropAdapter(inbox, InboxMeta.load(inbox)).fetch()

    assert any(warning.code == "decode_failed" for warning in result.warnings)
    assert all(warning.level is ParseLevel.ERROR for warning in result.warnings if warning.code == "decode_failed")
    summary = result.sources[0]
    assert summary.usable is False
    assert summary.physical_rows == 1
    assert summary.parsed_rows + summary.noise_rows == summary.physical_rows  # 不丢行


def test_dirty_row_is_error_and_makes_file_unusable(tmp_path: Path) -> None:
    raw = (HEADER + ROW_1 + "完全对不上表头的孤立内容\n").encode("utf-8")
    inbox = make_inbox(tmp_path, {"dirty.csv": raw})
    result = FileDropAdapter(inbox, InboxMeta.load(inbox)).fetch()

    malformed = [w for w in result.warnings if w.code == "row_malformed"]
    assert len(malformed) == 1
    assert malformed[0].level is ParseLevel.ERROR
    assert malformed[0].line_no == 3
    assert result.sources[0].usable is False
    assert result.sources[0].parsed_rows == 1
    assert result.sources[0].noise_rows == 1
    assert result.sources[0].parsed_rows + result.sources[0].noise_rows == result.sources[0].physical_rows


def test_row_conservation_across_all_noise_kinds(tmp_path: Path) -> None:
    content = (
        "机构编码,EXT-777\n"
        + HEADER
        + ROW_1
        + "\n"  # 空行
        + HEADER  # 重复表头
        + "第 2 页\n"  # 分页分隔
        + ROW_2
        + "孤立脏行\n"
    )
    inbox = make_inbox(tmp_path, {"mixed.csv": content.encode("utf-8")})
    result = FileDropAdapter(inbox, InboxMeta.load(inbox)).fetch()

    summary = result.sources[0]
    assert summary.parsed_rows == 2
    assert summary.noise_rows == summary.physical_rows - summary.parsed_rows
    assert summary.parsed_rows + summary.noise_rows == summary.physical_rows
    codes = {warning.code for warning in result.warnings}
    assert {"blank_row", "repeated_header", "page_separator", "row_malformed"} <= codes
    # 空行/分页/重复表头是 noise，不是脏行 error
    noise_levels = {w.code: w.level for w in result.warnings}
    assert noise_levels["blank_row"] is ParseLevel.INFO
    assert noise_levels["repeated_header"] is ParseLevel.WARNING
    assert noise_levels["page_separator"] is ParseLevel.WARNING


def test_long_field_truncated_and_external_org_from_meta(tmp_path: Path) -> None:
    long_name = "阿" * 100 + "西林胶囊"
    raw = (HEADER + f"{long_name},阿莫西林,0.25g,口服,0.5g,tid,5,2026-11-18\n").encode("utf-8")
    inbox = make_inbox(
        tmp_path,
        {"long.csv": raw},
        {"long.csv": {"source_org_code": "EXT-888", "source_org_name": "外院甲", "source_type": "external_rx_file"}},
    )
    result = FileDropAdapter(inbox, InboxMeta.load(inbox)).fetch()

    entry = result.entries[0]
    assert TRUNCATION_MARK in entry.drug_name
    assert len(entry.drug_name) <= 64
    assert long_name in entry.raw_text  # 原文不截断
    assert entry.source_org_code == "EXT-888"
    assert any(w.code == "field_truncated" for w in result.warnings)
