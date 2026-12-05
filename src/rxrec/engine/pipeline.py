"""装配编排器：路由 → 压密/估测并行 → 门限决策 → 留底/跳过。

对应源产品主路径 `orchestrator.rs` 的 `CompressionPipeline::run`：

    rayon::join(压密阶段, 并行估测阶段) → 门控决策 → 串行 offload
    → PipelineResult { steps_applied, bytes_saved, cache_keys }

本模块保留同样的三元组字段名与阶段顺序，并把 rayon 换成
``ThreadPoolExecutor``（线程数由 ``RXREC_WORKERS`` 控制）。纪律：

* **阶段结果逐步可查**——每次运行都返回 :class:`StageRecord` 列表；
* **失败即中止该链路显式报错**——异常消息与载荷不进日志，只留异常类型；
  估测器异常是例外：降级为保守留底，不整批崩；
* **并行确定性**——同输入两次运行的 ``steps_applied`` / ``cache_keys`` 集合相等。
"""

from __future__ import annotations

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import NoReturn

from rxrec.engine.bloat import estimate_for_route
from rxrec.engine.errors import RxrecError
from rxrec.engine.reformat import reformat
from rxrec.engine.router import Material, RouteDecision, annotate_source, route_material
from rxrec.engine.threshold import (
    ACTION_KEEP,
    ACTION_KEEP_TRUNCATED,
    Decision,
    ThresholdConfig,
    decide,
    load_threshold_config,
)
from rxrec.store.origins import OriginStore, marker_for, resolve

logger = logging.getLogger(__name__)

ENV_WORKERS = "RXREC_WORKERS"


def _default_workers() -> int:
    """CPU 核数的一半，最少 1。"""
    return max(1, (os.cpu_count() or 1) // 2)


DEFAULT_WORKERS = _default_workers()

#: 阶段名（可查、可断言）
STAGE_ROUTE = "route"
STAGE_REFORMAT = "reformat"
STAGE_ESTIMATE = "estimate"
STAGE_DECIDE = "decide"
STAGE_KEEP = "keep"
STAGE_SKIP = "skip"


@dataclass(frozen=True)
class PipelineConfig:
    """一次编排的配置快照。"""

    thresholds: ThresholdConfig = field(default_factory=load_threshold_config)
    workers: int = DEFAULT_WORKERS
    defaults_used: tuple[str, ...] = ()


def load_pipeline_config(
    env: dict[str, str] | None = None,
    *,
    estimator_errors: dict[str, str] | None = None,
) -> PipelineConfig:
    """从环境变量构建配置；``RXREC_WORKERS`` 缺失/非法回退默认值并提示。"""
    snapshot = os.environ if env is None else env
    thresholds = load_threshold_config(snapshot, estimator_errors=estimator_errors)
    used = list(thresholds.defaults_used)
    raw = snapshot.get(ENV_WORKERS, "")
    if not raw:
        used.append(ENV_WORKERS)
        workers = DEFAULT_WORKERS
        logger.warning("环境变量 %s 缺失，使用默认值 %s", ENV_WORKERS, workers)
    else:
        try:
            workers = max(1, int(raw))
        except (ValueError, TypeError):
            workers = DEFAULT_WORKERS
            used.append(ENV_WORKERS)
            logger.warning("环境变量 %s 取值非法，使用默认值 %s", ENV_WORKERS, workers)
    return PipelineConfig(thresholds=thresholds, workers=workers, defaults_used=tuple(used))


@dataclass(frozen=True)
class StageRecord:
    """一个阶段的可查记录（只含形态、动作、比值、哈希，不含载荷）。"""

    stage: str
    material: str
    route: str
    detail: str

    def as_dict(self) -> dict[str, object]:
        return {
            "stage": self.stage,
            "material": self.material,
            "route": self.route,
            "detail": self.detail,
        }


@dataclass
class PipelineResult:
    """编排结果：前三个字段与源仓 ``PipelineResult`` 对齐。"""

    steps_applied: list[str] = field(default_factory=list)
    bytes_saved: int = 0
    cache_keys: list[str] = field(default_factory=list)
    #: 阶段痕迹（源仓没有，供本产品逐步核查）
    stages: list[StageRecord] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "steps_applied": list(self.steps_applied),
            "bytes_saved": self.bytes_saved,
            "cache_keys": list(self.cache_keys),
            "stages": [stage.as_dict() for stage in self.stages],
        }


def _abort(stage: str, exc: BaseException) -> NoReturn:
    """失败即中止：只记异常类型，不记异常消息与载荷。"""
    if isinstance(exc, RxrecError):
        raise exc
    logger.error("装配流水线在 %s 阶段中止；异常类型 %s（异常消息已隐去）", stage, type(exc).__name__)
    raise RxrecError(f"装配流水线在 {stage} 阶段中止（异常类型 {type(exc).__name__}）") from None


def _normalize_material(item: Material | str) -> Material:
    return item if isinstance(item, Material) else Material(source="", content=item)


def _material_keys(materials: list[Material]) -> list[str]:
    """稳定且唯一的决策 key（同源多份材料追加序号）。"""
    keys: list[str] = []
    seen: dict[str, int] = {}
    for material in materials:
        base = material.source or "material"
        count = seen.get(base, 0)
        seen[base] = count + 1
        keys.append(base if count == 0 else f"{base}#{count + 1}")
    return keys


def _estimate_task(route: str, content: str) -> dict[str, object]:
    """估测任务包装：异常只回报类型名，供门限决策保守降级。"""
    try:
        ratio, sample_size = estimate_for_route(route, content)
        return {"ok": True, "ratio": ratio, "sample_size": sample_size}
    except Exception as exc:  # noqa: BLE001 - 估测器异常必须降级而非整批崩
        logger.error("估测器异常降级；异常类型 %s（异常消息已隐去）", type(exc).__name__)
        return {"ok": False, "error_type": type(exc).__name__}


def run(
    materials: list[Material | str],
    *,
    origin_store: OriginStore | None = None,
    config: PipelineConfig | None = None,
) -> PipelineResult:
    """跑一遍装配流水线。

    ``origin_store`` 不传时按 ``RXREC_ORIGINS_DB``/临时目录建库；留底动作真实落库。
    失败在任一阶段显式中止，异常消息与载荷不进日志。
    """
    settings = config or load_pipeline_config()
    result = PipelineResult()
    normalized = [_normalize_material(item) for item in materials]
    if not normalized:
        return result

    # 确定性：按 (来源, 原文) 排序后再分派；并行只加速，不改变结果集合。
    normalized.sort(key=lambda item: (item.source, item.content))
    keys = _material_keys(normalized)
    store = origin_store if origin_store is not None else OriginStore()

    # 阶段一：路由
    decisions: list[RouteDecision] = []
    for material in normalized:
        try:
            decision = route_material(material)
        except Exception as exc:  # noqa: BLE001 - 统一中止出口
            _abort(STAGE_ROUTE, exc)
        decisions.append(decision)
        result.stages.append(
            StageRecord(STAGE_ROUTE, material.source, decision.route, decision.hit_reason)
        )

    # 阶段二+三：压密与估测并行提交，按提交顺序回收，保证确定性
    with ThreadPoolExecutor(max_workers=settings.workers) as executor:
        reformat_futures = [
            executor.submit(reformat, material.content, decision.route)
            for material, decision in zip(normalized, decisions)
        ]
        estimate_futures = [
            executor.submit(_estimate_task, decision.route, material.content)
            for material, decision in zip(normalized, decisions)
        ]

        reformatted = []
        for future in reformat_futures:
            try:
                reformatted.append(future.result())
            except Exception as exc:  # noqa: BLE001 - 统一中止出口
                _abort(STAGE_REFORMAT, exc)

        estimates = []
        for future in estimate_futures:
            try:
                estimates.append(future.result())
            except Exception as exc:  # noqa: BLE001 - 统一中止出口
                _abort(STAGE_ESTIMATE, exc)

    for material, decision, packed in zip(normalized, decisions, reformatted):
        result.stages.append(
            StageRecord(
                STAGE_REFORMAT,
                material.source,
                decision.route,
                f"去噪 {len(packed.removed_noise)} 类，字段守恒={packed.conserved}",
            )
        )
        saved = max(
            0,
            len(material.content.encode("utf-8")) - len(packed.compressed.encode("utf-8")),
        )
        if saved:
            result.bytes_saved += saved
            result.steps_applied.append(f"reformat:{decision.route}")

    # 阶段四：门限决策（估测器异常只记类型名，降级为保守留底）
    bloat_values: dict[str, float | None] = {}
    estimator_errors: dict[str, str] = {}
    for key, material, decision, estimate in zip(keys, normalized, decisions, estimates):
        if estimate.get("ok"):
            bloat_values[key] = estimate.get("ratio")
        else:
            bloat_values[key] = None
            estimator_errors[key] = str(estimate.get("error_type", "UnknownError"))
        result.stages.append(
            StageRecord(
                STAGE_ESTIMATE,
                material.source,
                decision.route,
                (
                    f"估测值 {estimate.get('ratio')} 样本 {estimate.get('sample_size')}"
                    if estimate.get("ok")
                    else f"估测器异常 {estimate.get('error_type')} 已降级"
                ),
            )
        )

    threshold_config = replace(settings.thresholds, estimator_errors=estimator_errors)
    try:
        decisions_by_key: list[Decision] = decide(bloat_values, threshold_config)
    except Exception as exc:  # noqa: BLE001 - 统一中止出口
        _abort(STAGE_DECIDE, exc)

    for decision in decisions_by_key:
        result.stages.append(
            StageRecord(
                STAGE_DECIDE,
                decision.key,
                "",
                f"{decision.action}：{decision.reason}",
            )
        )

    # 阶段五：留底 / 跳过
    key_to_context = {
        key: (material, route_decision, packed)
        for key, material, route_decision, packed in zip(
            keys, normalized, decisions, reformatted
        )
    }
    for decision in decisions_by_key:
        material, route_decision, _ = key_to_context[decision.key]
        if decision.action == "skip":
            result.stages.append(
                StageRecord(STAGE_SKIP, material.source, route_decision.route, decision.reason)
            )
            continue
        annotated_source = annotate_source(route_decision, material.source)
        try:
            store.put(material.content, source=annotated_source)
        except Exception as exc:  # noqa: BLE001 - 写失败即中止
            _abort(STAGE_KEEP, exc)
        marker = marker_for(material.content)
        key = resolve(marker)
        result.cache_keys.append(key)
        result.steps_applied.append(f"offload:{route_decision.route}")
        result.stages.append(
            StageRecord(STAGE_KEEP, material.source, route_decision.route, f"留底标记 {marker}")
        )
        assert decision.action in (ACTION_KEEP, ACTION_KEEP_TRUNCATED)

    return result


class AssemblyPipeline:
    """`CompressionPipeline::run` 的对象形态：配置与留底库可复用。"""

    def __init__(
        self,
        config: PipelineConfig | None = None,
        origin_store: OriginStore | None = None,
    ) -> None:
        self.config = config or load_pipeline_config()
        self.origin_store = origin_store

    def run(self, materials: list[Material | str]) -> PipelineResult:
        return run(materials, config=self.config, origin_store=self.origin_store)


__all__ = [
    "ENV_WORKERS",
    "DEFAULT_WORKERS",
    "PipelineConfig",
    "load_pipeline_config",
    "StageRecord",
    "PipelineResult",
    "AssemblyPipeline",
    "run",
]
