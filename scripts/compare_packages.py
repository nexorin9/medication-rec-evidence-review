#!/usr/bin/env python3
"""比对两个导出包是否「同一输入跑两次」的等价包。

判据：**除时间戳字段外逐字节一致**。时间戳字段（``created_at`` /
``timestamp`` / ``reviewed_at`` / ``submitted_at`` …）在比对前被替换成占位符，
其余内容按字节比。

用法::

    python scripts/compare_packages.py <包A> <包B>

一致时退出码 0，不一致时退出码 1，并把差在哪一行 / 哪个文件写清楚。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rxrec.export.reproducible import stable_bytes  # noqa: E402


def collect_files(package_dir: Path) -> list[str]:
    """包内全部文件的相对路径（排序）。"""
    return sorted(
        path.relative_to(package_dir).as_posix()
        for path in package_dir.rglob("*")
        if path.is_file()
    )


def compare(left: Path, right: Path) -> list[str]:
    """返回差异清单（空清单 = 两包等价）。"""
    differences: list[str] = []

    left_files = set(collect_files(left))
    right_files = set(collect_files(right))
    for missing in sorted(left_files - right_files):
        differences.append(f"右侧缺文件：{missing}")
    for extra in sorted(right_files - left_files):
        differences.append(f"左侧缺文件：{extra}")

    for relative in sorted(left_files & right_files):
        left_bytes = stable_bytes(left / relative)
        right_bytes = stable_bytes(right / relative)
        if left_bytes == right_bytes:
            continue
        differences.append(
            f"内容不一致：{relative}"
            f"（左侧 {len(left_bytes)} 字节 / 右侧 {len(right_bytes)} 字节）"
        )
        left_lines = left_bytes.decode("utf-8", errors="replace").splitlines()
        right_lines = right_bytes.decode("utf-8", errors="replace").splitlines()
        for index in range(max(len(left_lines), len(right_lines))):
            left_line = left_lines[index] if index < len(left_lines) else "<缺>"
            right_line = right_lines[index] if index < len(right_lines) else "<缺>"
            if left_line != right_line:
                differences.append(
                    f"  第 {index + 1} 行不同：\n    左：{left_line}\n    右：{right_line}"
                )
    return differences


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="比对两个导出包是否等价（忽略时间戳字段）")
    parser.add_argument("left", type=Path, help="左侧导出包目录")
    parser.add_argument("right", type=Path, help="右侧导出包目录")
    args = parser.parse_args(argv)

    if not args.left.is_dir() or not args.right.is_dir():
        print("用法：compare_packages.py <包A目录> <包B目录>（两边都得是目录）", file=sys.stderr)
        return 2

    differences = compare(args.left, args.right)
    if not differences:
        print(f"两包等价（除时间戳字段外逐字节一致）：{args.left} ↔ {args.right}")
        return 0

    print(f"两包不等价，共 {len(differences)} 处差异：", file=sys.stderr)
    for line in differences:
        print(line, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
