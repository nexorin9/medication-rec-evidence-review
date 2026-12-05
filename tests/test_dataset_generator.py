"""合成脱敏重整数据集生成器（task 17）测试。

断言：seed 幂等、行数守恒、GB18030 生僻字往返不丢、压力集与 gold 目录物理隔离。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.gen_dataset import DEFAULT_SEED, generate

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_generate_is_idempotent_for_same_seed(tmp_path, monkeypatch) -> None:
    """同一 seed 两次生成，所有产物逐字节一致。"""
    generated = PROJECT_ROOT / "tests" / "samples" / "generated"
    stress = PROJECT_ROOT / "tests" / "stress"

    def snapshot() -> dict[str, bytes]:
        result: dict[str, bytes] = {}
        for base in (generated, stress):
            if base.exists():
                for path in sorted(base.rglob("*")):
                    if path.is_file():
                        result[str(path.relative_to(PROJECT_ROOT))] = path.read_bytes()
        return result

    generate(DEFAULT_SEED)
    first = snapshot()
    generate(DEFAULT_SEED)
    second = snapshot()
    assert first == second, "同一 seed 两次生成应逐字节一致"


def test_manifest_reports_scale_without_claiming_accuracy() -> None:
    manifest = json.loads((PROJECT_ROOT / "tests" / "stress" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["external_rx_rows"] == 2000
    assert manifest["lab_json_items"] == 500
    assert manifest["duplicate_rows"] == 300
    assert manifest["is_ground_truth"] is False
    assert "不进 tests/gold" in manifest["note"]


def test_gb18030_rare_char_roundtrip() -> None:
    rare = "𠮷"
    encoded = rare.encode("gb18030")
    assert encoded.decode("gb18030") == rare
    # 生成样例里确实含生僻字
    csv_path = PROJECT_ROOT / "tests" / "samples" / "generated" / "外院处方_生成样例.csv"
    assert rare in csv_path.read_bytes().decode("gb18030")


def test_row_conservation_stress_xlsx() -> None:
    from openpyxl import load_workbook

    path = PROJECT_ROOT / "tests" / "stress" / "压力集_处方2000行.xlsx"
    wb = load_workbook(path, read_only=True)
    sheet = wb.active
    data_rows = sheet.max_row - 2  # 去标题行与表头行
    wb.close()
    assert data_rows >= 2000, f"压力集处方行不足：{data_rows}"


def test_stress_and_gold_are_physically_isolated() -> None:
    """生成器标记字段绝不出现在 gold 夹具里。"""
    gold_dir = PROJECT_ROOT / "tests" / "gold"
    if not gold_dir.exists():
        pytest.skip("gold 夹具由 task 4 生成，尚未落盘")
    marker = '"is_ground_truth"'
    for path in gold_dir.rglob("*.json"):
        assert marker not in path.read_text(encoding="utf-8"), f"{path.name} 含生成器标记"


def test_seed_override_changes_nothing_structural() -> None:
    manifest = generate(20261119)
    assert manifest["external_rx_rows"] == 2000
    # 还原默认 seed，避免污染后续测试
    generate(DEFAULT_SEED)
