"""导出包清单 ``manifest.json``：这一批到底是什么、依据哪版规则、谁没取到。

清单是内审与追溯的入口。批次之间要能回答三个问题：

1. **这批的输入是什么**——逐个文件的 SHA-256（换了原件就换指纹）；
2. **依据是哪一版**——规则表版本与内容指纹（依据变了结论就可能变）；
3. **这批缺了什么**——每路取数是成功、不可用还是没取到，模型跑没跑。

对应源产品主路径里「结果落盘成可再读产物」的做法
（github_ref/headroom/headroom/evals/__main__.py 的 ``result.save(output)``）：
结果自带出处与门禁数字，事后能复算。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Sequence

from rxrec.adapters.base import SourceSummary
from rxrec.export.reproducible import file_digest, stable_digest
from rxrec.rules.table import RULES, RULESET_VERSION, ruleset_fingerprint

#: 导出包结构版本
PACKAGE_VERSION = "1.0"

#: 取数通道清单（key 是通道代号，value 是这一路做什么）
ROUTES: tuple[tuple[str, str], ...] = (
    ("regional_http", "区域平台调阅接口（外院用药记录）"),
    ("his_view", "本院 HIS 只读视图（本院医嘱与过敏史）"),
    ("file_drop", "外院处方 / 本院医嘱文件投递"),
)

#: 字典版本；外置可更新字典尚未接入时如实记「未接入」
DRUG_DICT_VERSION = "未接入"


def _now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def source_status(summary: SourceSummary) -> str:
    """一路取数的状态：成功 / 不可用 / 未取到。

    * **不可用**——这一路出了问题（error 级告警），拿到的数据不能用；
    * **未取到**——这一路通了但没有数据（空结果，等于没比较过）；
    * **成功**——这一路取到了可用数据。
    """
    if not summary.usable:
        return "不可用"
    if summary.parsed_rows == 0:
        return "未取到"
    return "成功"


@dataclass
class ModelStats:
    """模型调用统计（本轮模型是否参与、跑没跑、降没降级）。"""

    calls: int = 0
    failures: int = 0
    executed: bool = False
    degraded: bool = True
    endpoint_configured: bool = False
    model_name: str = ""
    note: str = ""

    @classmethod
    def from_env(cls) -> "ModelStats":
        """按当前环境推断模型状态（端点没配就如实说没配）。"""
        base_url = os.environ.get("MODEL_BASE_URL", "").strip()
        model_name = os.environ.get("MODEL_NAME", "").strip()
        configured = bool(base_url)
        return cls(
            calls=0,
            failures=0,
            executed=False,
            degraded=True,
            endpoint_configured=configured,
            model_name=model_name,
            note=(
                "本批只跑确定性规则，模型复核未执行"
                if configured
                else "模型端点未配置，本批只跑确定性规则，模型复核未执行"
            ),
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "calls": self.calls,
            "failures": self.failures,
            "executed": self.executed,
            "degraded": self.degraded,
            "endpoint_configured": self.endpoint_configured,
            "model_name": self.model_name,
            "note": self.note,
        }


@dataclass
class ManifestInputs:
    """清单的输入部分（文件与来源摘要）。"""

    input_files: list[dict[str, object]] = field(default_factory=list)
    sources: list[dict[str, object]] = field(default_factory=list)
    routes: list[dict[str, object]] = field(default_factory=list)


def build_manifest(
    *,
    patient_ref: str,
    batch_ref: str,
    input_files: Sequence[tuple[Path, str]],
    sources: Sequence[SourceSummary],
    counts: dict[str, int],
    model_stats: ModelStats | None = None,
    created_at: str | None = None,
    tool_version: str = "",
) -> dict[str, object]:
    """构建清单内容。"""
    stats = model_stats or ModelStats.from_env()

    inputs = []
    for path, source_org_code in input_files:
        path = Path(path)
        inputs.append(
            {
                "file": path.name,
                "sha256": file_digest(path),
                "bytes": path.stat().st_size,
                "source_org_code": source_org_code,
            }
        )

    source_rows = []
    for summary in sources:
        row = summary.as_dict()
        row["status"] = source_status(summary)
        source_rows.append(row)

    used_routes = {summary.route for summary in sources if summary.route}
    route_rows = []
    for code, description in ROUTES:
        if code in used_routes:
            status = "成功"
            reason = "本批已由该通道取到数据"
        else:
            status = "未取到"
            reason = "本批未由该通道取数（该通道未接入本批）"
        route_rows.append(
            {
                "route": code,
                "description": description,
                "status": status,
                "reason": reason,
            }
        )

    return {
        "package_version": PACKAGE_VERSION,
        "tool_version": tool_version,
        "created_at": created_at or _now_iso(),
        "patient_ref": patient_ref,
        "batch_ref": batch_ref,
        "ruleset": {
            "version": RULESET_VERSION,
            "fingerprint": ruleset_fingerprint(),
            "rules": [rule.rule_id for rule in RULES],
            "basis_files": sorted({rule.basis_file for rule in RULES}),
        },
        "dictionaries": {
            "drug_dict_version": DRUG_DICT_VERSION,
            "loaded": False,
            "note": "通用名→医保编码的外置字典尚未接入本批，编码类规则未执行",
        },
        "model": stats.as_dict(),
        "counts": dict(counts),
        "inputs": inputs,
        "sources": source_rows,
        "routes": route_rows,
    }


def attach_artifacts(
    manifest: dict[str, object],
    package_dir: Path,
    artifact_names: Sequence[str],
) -> dict[str, object]:
    """把产物清单写回 manifest（指纹按「去掉时间戳」口径，跨批次可比）。"""
    package_dir = Path(package_dir)
    artifacts = []
    for name in artifact_names:
        path = package_dir / name
        if not path.is_file():
            continue
        artifacts.append(
            {
                "file": name,
                "sha256": stable_digest(path),
                "bytes": path.stat().st_size,
            }
        )
    manifest["artifacts"] = artifacts
    return manifest


def write_manifest(path: Path, manifest: dict[str, object]) -> Path:
    """写清单。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


__all__ = [
    "DRUG_DICT_VERSION",
    "PACKAGE_VERSION",
    "ROUTES",
    "ManifestInputs",
    "ModelStats",
    "attach_artifacts",
    "build_manifest",
    "source_status",
    "write_manifest",
]
