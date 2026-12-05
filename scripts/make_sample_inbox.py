#!/usr/bin/env python3
"""生成投递目录样例（真实形态的外院处方导出件 + 本院医嘱导出件）。

样例刻意保留医院导出件里最常见的手艺：

* 多行表头（标题、科室、机构编码、处方信息各占一行）；
* 合并单元格（标题整行合并、给药途径与备注跨行合并）；
* 空行、分页分隔行、翻页重复表头行；
* GB18030 生僻字（外院 CSV 用 GB18030 落盘，xlsx 内嵌四字节生僻字）；
* 超长字段（超长规格被截断，但原文仍逐字留在 raw_text 里）。

用法::

    python scripts/make_sample_inbox.py --out tests/samples/inbox
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from openpyxl import Workbook

HEADERS = ["序号", "药品名称", "通用名", "规格", "单次剂量", "频次", "疗程(天)", "给药途径", "备注"]

LONG_SPEC = (
    "100ml:0.6g（每毫升含盐酸氨溴索6mg，辅料：蔗糖、柠檬酸、羟丙甲纤维素、"
    "苯甲酸钠、薄荷脑、香精、纯化水等，具体成分与含量以药品说明书为准）"
)
RARE_CHARS_NOTE = "患者曾服用「𠮷䶮」制剂（脱敏样例），剂量不详，待外院药师核实"

EXTERNAL_ROWS = [
    ["1", "阿莫仙胶囊", "阿莫西林", "0.25g*24粒", "0.5g", "bid", "7", "口服", "青霉素类过敏史待核"],
    ["2", "阿托伐他汀钙片", "阿托伐他汀", "20mg*7片", "20mg", "qn", "30", "", ""],
    ["3", "硝酸甘油片", "硝酸甘油", "0.5mg*24片", "0.5mg", "prn", "15", "舌下含服", "备用心绞痛发作时含服"],
    ["4", "缬沙坦胶囊", "缬沙坦", "80mg*7粒", "80mg", "qd", "30", "口服", "长期服用，原发高血压"],
    ["5", "氢氯噻嗪片", "氢氯噻嗪", "25mg*100片", "12.5mg", "qd", "30", "口服", "长期服用，注意电解质"],
    ["6", "盐酸氨溴索口服液", "氨溴索", LONG_SPEC, "10ml", "qd", "7", "口服", RARE_CHARS_NOTE],
]

LOCAL_ROWS = [
    ["1", "阿莫西林胶囊", "阿莫西林", "0.25g*24粒", "0.5g", "口服", "bid", "7", "2026-11-16 09:12", "执行中"],
    ["2", "瑞舒伐他汀钙片", "瑞舒伐他汀", "10mg*7片", "10mg", "口服", "qn", "30", "2026-11-16 09:12", "执行中"],
    ["3", "琥珀酸美托洛尔缓释片", "美托洛尔", "47.5mg*7片", "47.5mg", "口服", "qd", "30", "2026-11-16 09:20", "执行中"],
    ["4", "盐酸二甲双胍片", "二甲双胍", "0.5g*60片", "0.5g", "口服", "tid", "30", "2026-11-16 09:20", "执行中"],
]

LOCAL_HEADER = ["序号", "药品名称", "通用名", "规格", "单次剂量", "给药途径", "频次", "疗程", "开立时间", "医嘱状态"]

INBOX_META = {
    "patient_ref": "PX-2026-0011",
    "batch_ref": "B-20261118-01",
    "files": {
        "外院处方_脱敏样例.xlsx": {
            "source_org_code": "EXT-037",
            "source_org_name": "××市第一人民医院",
            "source_type": "external_rx_file",
        },
        "本院医嘱导出.csv": {
            "source_org_code": "LOCAL",
            "source_org_name": "本院",
            "source_type": "local_order_file",
        },
    },
}


def build_external_workbook(path: Path) -> None:
    """外院处方导出件：多行表头 + 合并单元格 + 空行脏行 + 超长字段 + 生僻字。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "带药单"

    sheet.merge_cells("A1:I1")
    sheet["A1"] = "××市第一人民医院 出院带药单（脱敏样例）"
    sheet.merge_cells("A2:I2")
    sheet["A2"] = "科室：心血管内科　病区：脱敏-病区　医师：脱敏-医师A"
    sheet["A3"] = "机构编码"
    sheet["B3"] = "EXT-037"
    sheet["C3"] = "导出日期"
    sheet["D3"] = "2026-11-18"
    sheet.merge_cells("A4:B4")
    sheet["A4"] = "处方信息"
    sheet.merge_cells("C4:I4")
    sheet["C4"] = "记录号：脱敏-REC-0001　类型：出院带药"

    header_row = 5
    for col_no, title in enumerate(HEADERS, start=1):
        sheet.cell(row=header_row, column=col_no, value=title)

    for offset, values in enumerate(EXTERNAL_ROWS):
        row_no = header_row + 1 + offset
        for col_no, value in enumerate(values, start=1):
            sheet.cell(row=row_no, column=col_no, value=value)

    # 给药途径与备注跨行合并（外院导出常见：相同取值纵向合并一次）
    sheet.merge_cells(start_row=header_row + 1, start_column=8, end_row=header_row + 2, end_column=8)
    sheet.merge_cells(start_row=header_row + 1, start_column=9, end_row=header_row + 2, end_column=9)

    blank_row = header_row + 1 + len(EXTERNAL_ROWS) + 1
    separator_row = blank_row + 1
    repeated_header_row = separator_row + 1
    sheet.cell(row=separator_row, column=2, value="———— 第 2 页 ————")
    for col_no, title in enumerate(HEADERS, start=1):
        sheet.cell(row=repeated_header_row, column=col_no, value=title)

    workbook.save(path)


def build_local_csv(path: Path) -> None:
    """本院医嘱导出件：GB18030 落盘（含四字节生僻字可承载字符）。"""
    lines = [",".join(LOCAL_HEADER)]
    lines.extend(",".join(row) for row in LOCAL_ROWS)
    text = "\n".join(lines) + "\n"
    path.write_bytes(text.encode("gb18030"))


def main() -> None:
    parser = argparse.ArgumentParser(description="生成投递目录样例")
    parser.add_argument("--out", default="tests/samples/inbox", type=Path, help="投递目录")
    args = parser.parse_args()

    inbox: Path = args.out
    inbox.mkdir(parents=True, exist_ok=True)
    build_external_workbook(inbox / "外院处方_脱敏样例.xlsx")
    build_local_csv(inbox / "本院医嘱导出.csv")
    (inbox / "_inbox_meta.json").write_text(
        json.dumps(INBOX_META, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"样例已写入 {inbox}：外院 xlsx 1 份 / 本院 csv 1 份 / 元信息 1 份")


if __name__ == "__main__":
    main()
