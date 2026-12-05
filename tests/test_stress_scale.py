"""压力集规模 benchmark（task 42）测试。

吞吐与行数守恒断言、超大字段与 5000 行文件不崩断言。压力集只做吞吐与鲁棒性，
不参与通过判定、不用于声称准确率。
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from openpyxl import Workbook

from rxrec.adapters.file_drop import FileDropAdapter, InboxMeta

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STRESS = PROJECT_ROOT / "tests" / "stress"


def _parse_single_file(path: Path, tmp_path: Path) -> object:
    """把单个文件放进临时投递目录，用公开 API 解析。"""
    inbox = tmp_path / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, inbox / path.name)
    meta = InboxMeta(
        files={path.name: {"source_org_code": "HOSP-STRESS", "source_type": "外院处方"}}
    )
    return FileDropAdapter(inbox, meta).fetch()


def test_stress_manifest_declares_no_accuracy_claim() -> None:
    manifest = json.loads((STRESS / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["external_rx_rows"] == 2000
    assert manifest["lab_json_items"] == 500
    assert manifest["is_ground_truth"] is False


def test_2000_row_batch_throughput_and_conservation(tmp_path) -> None:
    """2000 行压力集跑批：行数守恒 + 吞吐有界（只报数，不参与门禁）。"""
    path = STRESS / "压力集_处方2000行.xlsx"
    assert path.exists()
    started = time.perf_counter()
    batch = _parse_single_file(path, tmp_path)
    elapsed = time.perf_counter() - started
    source = batch.sources[0]
    assert source.physical_rows == source.parsed_rows + source.noise_rows, "行数必须守恒"
    assert source.parsed_rows >= 2000, f"丢行：只解析到 {source.parsed_rows} 条"
    assert elapsed < 60, f"2000 行解析过慢：{elapsed:.2f} 秒"


def test_huge_field_and_5000_rows_do_not_crash(tmp_path) -> None:
    """单条超大字段（10 万字符）与 5000 行文件不崩、不静默丢数据。"""
    wb = Workbook()
    ws = wb.active
    ws.append(["序号", "药品名称", "通用名", "规格", "单次剂量", "频次", "疗程", "给药途径"])
    ws.append(["1", "阿莫西林胶囊" + "长" * 100_000, "阿莫西林", "0.25g", "0.5", "qd", "7天", "口服"])
    for i in range(2, 5001):
        ws.append([str(i), f"药品{i}", f"通用名{i}", "1g", "1", "qd", "7天", "口服"])
    path = tmp_path / "超大字段5000行.xlsx"
    wb.save(path)
    wb.close()
    batch = _parse_single_file(path, tmp_path / "sub")
    source = batch.sources[0]
    assert source.parsed_rows >= 5000, f"5000 行丢行：只解析到 {source.parsed_rows} 条"
    # 超长字段被截断并标 truncated（值层面），原文 raw_text 仍逐字保留
    assert any("已截断" in entry.spec or "已截断" in entry.drug_name for entry in batch.entries[:1]) or any(
        "已截断" in w.message for w in batch.warnings
    ), "超长字段应被截断并标记"
