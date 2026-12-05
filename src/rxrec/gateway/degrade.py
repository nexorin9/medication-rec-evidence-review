"""模型不可达时的降级路径与恢复联动接口。

降级只做确定性规则判定；依赖表述归一的 finding 一律改判 ``undecidable``，
在 ``suggestion_draft`` 里留下 ``normalization_not_executed`` 标记（不改 Finding 类），
并禁止写回。模型恢复后用同一幂等键重跑同批：只差模型候选部分，确定性判定、
finding_id 与原文证据都不变，因此不会产生第二份复核单。

导出的 manifest 与审计沿用本模块提供的文案/接口，export 模块保持稳定 API 不改。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rxrec.adapters.base import BatchParseResult
from rxrec.engine.errors import RxrecError
from rxrec.findings.model import Finding, initial_review_status
from rxrec.gateway.model import CallMetadata, ModelGateway, ModelUnavailableError
from rxrec.gateway.prompts import UNDECIDABLE, validate_judgements
from rxrec.rules.engine import evaluate_findings
from rxrec.rules.table import get_rule

#: 导出包头部与 CLI 摘要共用的降级文案（"模型复核未执行"是判据，勿改字）
DEGRADATION_HEADER = "模型复核未执行（降级模式：仅规则判定，禁止写回）"

#: finding.suggestion_draft 里的降级标记
NORMALIZATION_MARKER = "normalization_not_executed"

#: 降级标记正文（只提示人工核对，不产出任何临床处置意见）
_DEGRADED_NOTE = (
    "[normalization_not_executed] 模型复核未执行，表述归一未执行；"
    "本条改判 undecidable，需人工逐条核对；禁止自动写回。"
)


def degradation_header() -> str:
    """导出包头部文案：显式标注本批模型复核未执行。"""
    return DEGRADATION_HEADER


def cli_summary_line(degraded: bool) -> str:
    """CLI 摘要里落一处降级提示（非降级态返回空行内容）。"""
    return DEGRADATION_HEADER if degraded else "模型复核已执行，候选信息仅供人工核对"


def assert_not_degraded(degraded: bool) -> None:
    """写回前置门禁：降级态直接拒绝，抛 :class:`RxrecError`。"""
    if degraded:
        raise RxrecError(
            "当前为降级态：模型复核未执行，禁止写回",
            hint="请先完成模型复核并重新出包，或改为人工逐条复核后线下提交",
        )


def is_normalization_dependent(finding: Finding) -> bool:
    """这条 finding 的可判定性是否依赖表述归一（按规则表的 decidability 判）。"""
    try:
        rule = get_rule(finding.basis_rule_id)
    except KeyError:
        return False
    return "归一" in rule.decidability


def mark_normalization_not_executed(findings: list[Finding]) -> list[Finding]:
    """把依赖归一的 finding 改判 undecidable，并在意见草稿里留标记。

    只改实例的 ``verdict`` / ``review_status`` / ``suggestion_draft`` 三个字段，
    不新增属性、不改 Finding 类定义；finding_id 与证据引用保持原样，
    这样恢复后重跑仍是同一条 finding，不会重复写回。
    """
    for finding in findings:
        if not is_normalization_dependent(finding):
            continue
        finding.verdict = UNDECIDABLE
        finding.review_status = initial_review_status(UNDECIDABLE)
        if NORMALIZATION_MARKER not in finding.suggestion_draft:
            separator = "" if not finding.suggestion_draft else "\n"
            finding.suggestion_draft += separator + _DEGRADED_NOTE
    return findings


def idempotency_key_for(patient_ref: str, batch_ref: str) -> str:
    """幂等键：``sha256(patient_ref + '|' + batch_ref)``，与请求头同值。

    恢复联动：模型恢复后重跑同批仍用本键。同一键 + 同一载荷指纹 → 返回同一回执号，
    不产生第二份复核单；同一键 + 不同载荷指纹 → 写回侧拒绝并报错，不覆盖既有复核单。
    载荷指纹见 :func:`payload_fingerprint`（只取确定性字段，模型候选不参与）。
    """
    digest = hashlib.sha256(f"{patient_ref}|{batch_ref}".encode("utf-8")).hexdigest()
    return digest.lower()


def payload_fingerprint(findings: list[Finding]) -> str:
    """载荷指纹：只取确定性身份字段，恢复后补上的模型候选不改变它。"""
    identity = [
        [f.finding_id, f.basis_rule_id, [ref.locator for ref in f.evidence_refs]]
        for f in findings
    ]
    payload = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass
class FallbackResult:
    """一次（可能降级的）批次判定结果。"""

    findings: list[Finding] = field(default_factory=list)
    degraded: bool = True
    header: str = ""
    note: str = ""
    failures: list[dict] = field(default_factory=list)
    metadata: CallMetadata | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "degraded": self.degraded,
            "header": self.header,
            "note": self.note,
            "findings": [f.as_dict() for f in self.findings],
            "failures": self.failures,
            "call": self.metadata.as_dict() if self.metadata else None,
        }


def _valid_lines_from(batch: BatchParseResult) -> set[tuple[str, int]]:
    return {(source, line_no) for source, line_no, _text in batch.index.items()}


def _attach_candidates(findings: list[Finding], judgements: list[dict]) -> None:
    """把合规的模型候选附到对应 finding 的意见草稿，绝不改判定态。

    模型输出永远只是候选信息：不推进 verdict、不推进 review_status，
    也不生成新的 finding。注释只由确定性字段拼成（无时间戳/随机数），
    保证 finding_id 与载荷指纹在恢复重跑后不变。
    """
    by_locator: dict[tuple[str, int], list[Finding]] = {}
    by_generic: dict[str, list[Finding]] = {}
    for finding in findings:
        for ref in finding.evidence_refs:
            by_locator.setdefault((ref.source, ref.line_no), []).append(finding)
        if finding.generic_name:
            by_generic.setdefault(finding.generic_name, []).append(finding)
    for judgement in judgements:
        reason = str(judgement.get("reason", ""))[:80]
        review_hint = "（需人工复核）" if judgement.get("needs_manual_review") else ""
        note = (
            f"模型候选：规则 {judgement['candidate_basis_id']}，"
            f"归一为「{judgement['drug_normalized']}」；{reason}{review_hint}"
        )
        matched = list(by_locator.get((judgement["source"], judgement["line_no"]), []))
        if not matched:
            matched = by_generic.get(judgement.get("drug_normalized", ""), [])
        for finding in matched:
            if note not in finding.suggestion_draft:
                separator = "" if not finding.suggestion_draft else "\n"
                finding.suggestion_draft += separator + note


def run_with_fallback(
    batch: BatchParseResult,
    *,
    gateway: ModelGateway | None = None,
    prompt: str = "",
    context: str | dict | list = "",
    degraded: bool = False,
    valid_lines: set[tuple[str, int]] | None = None,
) -> FallbackResult:
    """跑确定性规则；模型不可达/未配置时降级并标注，绝不因此失败中止。

    模型输出即使合规也只作为候选信息附在意见草稿里，不推进任何业务状态；
    不可解析、校验失败或行号越界的条目记入 ``failures`` 并判 undecidable。
    """
    findings = evaluate_findings(batch)
    lines = _valid_lines_from(batch) if valid_lines is None else set(valid_lines)
    failures: list[dict] = []
    metadata: CallMetadata | None = None

    is_degraded = degraded or gateway is None
    if not is_degraded:
        try:
            payload = gateway.structured_judgements(prompt, context)
        except ModelUnavailableError as exc:
            is_degraded = True
            failures.append(
                {"reason": "model_unavailable", "verdict": UNDECIDABLE, "detail": exc.reason}
            )
        else:
            metadata = gateway.last_call
            # structured_judgements 的外壳带 failures 字段，而 validate_judgements
            # 只接受纯 {"judgements": ...}：这里只把 judgements 交给校验，避免
            # 合规候选被误判为 unexpected_top_level_field 而丢失。
            valid, invalid = validate_judgements(
                {"judgements": payload.get("judgements", [])}, lines
            )
            failures.extend(invalid)
            for failure in payload.get("failures", []):
                failures.append(dict(failure))
            _attach_candidates(findings, valid)

    if is_degraded:
        mark_normalization_not_executed(findings)

    return FallbackResult(
        findings=findings,
        degraded=is_degraded,
        header=degradation_header() if is_degraded else "",
        note=cli_summary_line(is_degraded),
        failures=failures,
        metadata=metadata,
    )


def degradation_reason(package_dir: Path) -> str:
    """判据说明：包里哪一处写明模型复核未执行；未降级返回空串。"""
    package_dir = Path(package_dir)
    manifest_path = package_dir / "manifest.json"
    if not manifest_path.is_file():
        return "缺少 manifest.json，无法确认模型复核是否执行"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return "manifest.json 无法解析，无法确认模型复核是否执行"
    if isinstance(manifest, dict) and bool(manifest.get("model", {}).get("degraded", False)):
        return "manifest.json 的 model.degraded 为真"
    # 头部文案可能写在清单或任一文本产物的首部，只看首部避免读入大文件
    for name in ("manifest.json", "review_table.csv", "findings.jsonl", "audit.jsonl"):
        path = package_dir / name
        if not path.is_file():
            continue
        try:
            head = path.read_text(encoding="utf-8", errors="replace")[:4096]
        except OSError:
            continue
        if "模型复核未执行" in head:
            return f"{name} 头部标注「模型复核未执行」"
    return ""


def degraded_from_package(package_dir: Path) -> bool:
    """从导出包判断是否降级态（submit 写回前置门禁用）。"""
    return bool(degradation_reason(package_dir))


__all__ = [
    "DEGRADATION_HEADER",
    "NORMALIZATION_MARKER",
    "FallbackResult",
    "assert_not_degraded",
    "cli_summary_line",
    "degradation_header",
    "degradation_reason",
    "degraded_from_package",
    "idempotency_key_for",
    "is_normalization_dependent",
    "mark_normalization_not_executed",
    "payload_fingerprint",
    "run_with_fallback",
]
