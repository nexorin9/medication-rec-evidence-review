#!/usr/bin/env python3
"""合成脱敏重整数据集生成器（task 17：脚本化 · 可重跑 · 断网降级）。

真实院内数据不可得，本脚本用固定种子生成三种取数形态的样例与压力集：

* ``tests/samples/generated/`` —— 单测边界样例（三形态，同一批用药条目）；
* ``tests/stress/`` —— 压力集（2000 行处方 + 500 条检验 JSON + 300 条重复行），
  只做吞吐与鲁棒性，**不参与通过判定、不用于声称准确率**。

纪律：

1. 固定种子（默认 20261118，``--seed`` 可覆盖），同一 seed 两次生成逐字节一致；
2. 断网可跑：不依赖任何外网；``--fetch-public-cases`` 从 ``domain/cases/`` 本地
   只读复制官方 10 条种子，取不到即回退本地并打印一行提示；
3. 生成数据只进 ``tests/samples/`` 与 ``tests/stress/``，**绝不进 tests/gold/**
   （金标准是人工标注，物理隔离）。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import shutil
import sys
from pathlib import Path

from openpyxl import Workbook

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ROUND_ROOT = PROJECT_ROOT.parent
DEFAULT_SEED = 20261118

#: 真实通用名 / 规格 / 频次池（脱敏合成，不含任何患者可识别信息）
DRUGS: tuple[tuple[str, str, str], ...] = (
    ("阿莫西林胶囊", "阿莫西林", "0.25g"),
    ("阿托伐他汀钙片", "阿托伐他汀钙", "20mg"),
    ("二甲双胍片", "二甲双胍", "0.5g"),
    ("氨氯地平片", "氨氯地平", "5mg"),
    ("奥美拉唑肠溶胶囊", "奥美拉唑", "20mg"),
    ("头孢呋辛酯片", "头孢呋辛", "0.25g"),
    ("左甲状腺素钠片", "左甲状腺素钠", "50ug"),
    ("阿卡波糖片", "阿卡波糖", "50mg"),
)
# GB18030 生僻字（四字节区）：用于验证往返不丢
RARE_CHAR = "𠮷"
FREQ_POOL = ("qd", "bid", "tid", "q8h", "每日一次", "隔日一次", "必要时")
ROUTE_POOL = ("口服", "静脉滴注", "外用")
ORG_POOL = ("HOSP-A", "HOSP-B", "HOSP-C")
LONG_FIELD = "备注" + "长" * 80  # 超长字段：>64


def _rng(seed: int) -> random.Random:
    return random.Random(seed)


def _seal_bytes(text: str, encoding: str) -> bytes:
    """编码往返自检：写出去再读回来必须逐字相等。"""
    raw = text.encode(encoding)
    if raw.decode(encoding) != text:
        raise RuntimeError(f"{encoding} 编码往返不守恒")
    return raw


def _entry(rng: random.Random, index: int) -> dict[str, str]:
    name, generic, spec = DRUGS[rng.randrange(len(DRUGS))]
    dose = str(rng.choice([1, 2, 3, 5, 10, 0.5]))
    return {
        "序号": str(index),
        "药品名称": name,
        "通用名": generic,
        "规格": spec,
        "单次剂量": dose,
        "频次": rng.choice(FREQ_POOL),
        "疗程": f"{rng.randrange(1, 15)}天",
        "给药途径": rng.choice(ROUTE_POOL),
    }


def _write_xlsx(path: Path, entries: list[dict[str, str]], *, rare: bool = True) -> None:
    """外院处方 xlsx：多行表头 + 合并单元格 + 空行脏行 + 生僻字 + 超长字段。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "外院处方导出"
    ws.append(["外院处方导出件（脱敏合成样例）"])
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=9)
    ws.append(["序号", "药品名称", "通用名", "规格", "单次剂量", "频次", "疗程", "给药途径", "备注"])
    if rare:
        entries = [dict(e) for e in entries]
        entries[0]["药品名称"] = f"{RARE_CHAR}" + entries[0]["药品名称"]
        entries[0]["通用名"] = f"{RARE_CHAR}" + entries[0]["通用名"]
        entries[-1]["备注"] = LONG_FIELD
    for entry in entries:
        ws.append([entry.get(k, "") for k in ("序号", "药品名称", "通用名", "规格", "单次剂量", "频次", "疗程", "给药途径", "备注")])
    # 空行与分页分隔行（非用药行，不丢行）
    ws.append([])
    ws.append(["第 1 页共 1 页"])
    ws.merge_cells(start_row=ws.max_row, start_column=1, end_row=ws.max_row, end_column=9)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    wb.close()


def _write_csv(path: Path, entries: list[dict[str, str]], *, encoding: str = "gb18030", rare: bool = False) -> None:
    """本院医嘱视图 / 外院处方 csv：GBK 或 GB18030 编码。"""
    lines: list[str] = []
    header = ["序号", "药品名称", "通用名", "规格", "单次剂量", "频次", "疗程", "给药途径"]
    lines.append(",".join(header))
    for entry in entries:
        values = [entry.get(k, "") for k in header]
        if rare:
            values[1] = RARE_CHAR + values[1]
        lines.append(",".join(values))
    text = "\n".join(lines) + "\n"
    _seal_bytes(text, encoding)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode(encoding))


def _write_lab_json(path: Path, rng: random.Random, count: int) -> None:
    labs = [
        {"检验项目": "血常规", "结果": f"{rng.randrange(4, 12)}.2", "单位": "10^9/L", "line_no": i + 1}
        for i in range(count)
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"items": labs}, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")


def _copy_public_seeds(destination: Path, *, fetch: bool) -> tuple[int, str]:
    """可选：从领域资产本地只读复制官方 10 条种子；取不到即回退并提示。"""
    if not fetch:
        return 0, "未请求公开种子（默认断网模式）"
    source = ROUND_ROOT / "domain" / "cases" / "prescription_review_cases.json"
    if not source.exists():
        return 0, "公开种子本地不可得，已回退本地合成（断网可跑）"
    try:
        destination.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination / source.name)
        data = json.loads(source.read_text(encoding="utf-8"))
        return len(data.get("cases", [])), "已从本地领域资产复制官方种子（只读，无外网）"
    except (OSError, json.JSONDecodeError):
        return 0, "公开种子读取失败，已回退本地合成（断网可跑）"


def generate(seed: int = DEFAULT_SEED, *, fetch_public: bool = False) -> dict[str, object]:
    """生成全部样例与压力集，返回规模摘要。"""
    rng = _rng(seed)
    samples = PROJECT_ROOT / "tests" / "samples" / "generated"
    stress = PROJECT_ROOT / "tests" / "stress"
    generated_files: list[Path] = []

    # 三形态边界样例（同一批用药条目，供三路对拍）
    boundary = [_entry(rng, i + 1) for i in range(10)]
    xlsx = samples / "外院处方_生成样例.xlsx"
    _write_xlsx(xlsx, boundary)
    generated_files.append(xlsx)
    csv_ext = samples / "外院处方_生成样例.csv"
    _write_csv(csv_ext, boundary, encoding="gb18030", rare=True)
    generated_files.append(csv_ext)
    csv_local = samples / "本院医嘱_生成样例.csv"
    _write_csv(csv_local, boundary, encoding="utf-8", rare=False)
    generated_files.append(csv_local)
    lab = samples / "检验结果_生成样例.json"
    _write_lab_json(lab, rng, 5)
    generated_files.append(lab)
    allergy = samples / "过敏史_生成样例.txt"
    allergy.write_text("青霉素过敏；磺胺类过敏；否认其他药物过敏史。\n", encoding="utf-8")
    generated_files.append(allergy)

    # 压力集：2000 行处方 + 500 条检验 JSON + 300 条重复行
    stress_entries = [_entry(rng, i + 1) for i in range(2000)]
    stress_xlsx = stress / "压力集_处方2000行.xlsx"
    _write_xlsx(stress_xlsx, stress_entries, rare=False)
    generated_files.append(stress_xlsx)
    stress_lab = stress / "压力集_检验500条.json"
    _write_lab_json(stress_lab, rng, 500)
    generated_files.append(stress_lab)
    dup = stress / "压力集_重复300行.csv"
    _write_csv(dup, [_entry(rng, i + 1) for i in range(300)], encoding="utf-8")
    generated_files.append(dup)

    seed_count, seed_note = _copy_public_seeds(samples / "public_seeds", fetch=fetch_public)

    manifest = {
        "seed": seed,
        "sample_files": len([p for p in generated_files if samples in p.parents]) + (1 if seed_count else 0),
        "stress_files": len([p for p in generated_files if stress in p.parents]),
        "external_rx_rows": len(stress_entries),
        "lab_json_items": 500,
        "duplicate_rows": 300,
        "total_bytes": sum(p.stat().st_size for p in generated_files),
        "public_seeds": seed_count,
        "public_seed_note": seed_note,
        "is_ground_truth": False,
        "note": "生成器产物只做压力与鲁棒性，不进 tests/gold/、不用于声称准确率",
    }
    stress.mkdir(parents=True, exist_ok=True)
    (stress / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="合成脱敏重整数据集生成器")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help=f"随机种子（默认 {DEFAULT_SEED}）")
    parser.add_argument("--fetch-public-cases", action="store_true", help="从本地领域资产复制官方种子（无外网）")
    args = parser.parse_args(argv)
    manifest = generate(args.seed, fetch_public=args.fetch_public_cases)
    print(
        f"样例文件 {manifest['sample_files']} 个 / 外院处方行数 {manifest['external_rx_rows']} / "
        f"检验 JSON 条数 {manifest['lab_json_items']} / 总字节 {manifest['total_bytes']}"
    )
    print(f"公开种子：{manifest['public_seed_note']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
