"""原文留底：把这一批用到的来源材料原样留在导出包里。

留底的意义是**可回查**：结论说「外院处方第 6 行写着阿莫西林」，
药师与内审要能看到那一行到底长什么样。留底是**逐字节**的原件副本——
改了字就等于改了证据。

留底同样受脱敏自检约束（spec.md §10）：留底里留着原文，更不能夹带
患者可识别信息；自检在 :mod:`rxrec.export.redact` 里做。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Sequence

from rxrec.adapters.base import SourceSummary
from rxrec.export.reproducible import file_digest

#: 留底子目录名
ORIGINS_DIRNAME = "origins"

#: 留底索引文件名
ORIGINS_INDEX_NAME = "index.json"


def _count_lines(path: Path) -> int:
    """数物理行数（二进制文件按 0 记，交给读取方自己看）。"""
    try:
        with path.open("rb") as handle:
            return sum(1 for _ in handle)
    except OSError:  # pragma: no cover - 防御式
        return 0


def write_origins(
    package_dir: Path,
    inbox: Path,
    sources: Sequence[SourceSummary],
) -> tuple[Path, dict[str, dict[str, object]]]:
    """把来源材料原样复制进 ``origins/``，并写一份留底索引。

    返回 (留底目录, 留底索引)。索引里每个来源记文件名、SHA-256、字节数、
    行数与留底内的相对路径——内审按它核对「留底的就是原件」。
    """
    package_dir = Path(package_dir)
    inbox = Path(inbox)
    origins_dir = package_dir / ORIGINS_DIRNAME
    origins_dir.mkdir(parents=True, exist_ok=True)

    index: dict[str, dict[str, object]] = {}
    for summary in sources:
        source_file = summary.source
        origin_path = inbox / source_file
        if not origin_path.is_file():
            continue
        target = origins_dir / source_file
        shutil.copyfile(origin_path, target)
        index[source_file] = {
            "origin_file": f"{ORIGINS_DIRNAME}/{source_file}",
            "sha256": file_digest(target),
            "bytes": target.stat().st_size,
            "lines": _count_lines(target),
            "source_org_code": summary.source_org_code,
            "source_type": summary.source_type,
        }

    index_payload = {
        "count": len(index),
        "origins": {key: index[key] for key in sorted(index)},
    }
    (origins_dir / ORIGINS_INDEX_NAME).write_text(
        json.dumps(index_payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return origins_dir, index


__all__ = ["ORIGINS_DIRNAME", "ORIGINS_INDEX_NAME", "write_origins"]
