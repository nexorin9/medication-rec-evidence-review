"""findings.jsonl 导出：机器可读的判定集，每行一条 finding。"""

from __future__ import annotations

import json
from pathlib import Path

from rxrec.findings.model import Finding


def write_findings_jsonl(path: Path, findings: list[Finding]) -> Path:
    """每行一个 JSON 对象的判定集（供下游系统与留底检索消费）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for finding in findings:
            handle.write(json.dumps(finding.as_dict(), ensure_ascii=False, sort_keys=True))
            handle.write("\n")
    return path


def read_findings_jsonl(path: Path) -> list[dict]:
    """读回判定集（便于回查与测试）。"""
    rows: list[dict] = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


__all__ = ["write_findings_jsonl", "read_findings_jsonl"]
