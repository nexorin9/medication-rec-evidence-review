"""装配编排器测试：阶段顺序、三元组、失败中止、载荷不入日志、并行确定性。"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

import rxrec.engine.pipeline as pipeline
from rxrec.engine.errors import RxrecError
from rxrec.engine.pipeline import (
    PipelineConfig,
    PipelineResult,
    load_pipeline_config,
    run,
)
from rxrec.engine.router import Material
from rxrec.engine.threshold import ThresholdConfig
from rxrec.store.origins import OriginStore

EXTERNAL_RX = (
    "药品编码,药品名称,剂量,单位,频次,来源机构\n"
    "A001   阿莫西林   0.5   g   tid   ORG-1\n"
    "A002   布洛芬   0.2   g   bid   ORG-1\n"
    "A003   阿莫西林   0.5   g   tid   ORG-1"
)
LOCAL_ORDER = "医嘱号,药品名称,剂量,单位,频次,疗程\nO-1,阿莫西林,0.5,g,tid,7"
LAB_JSON = '{"检验项目":"血常规","指标":{"白细胞":7.2}}'
ALLERGY = "青霉素过敏：皮疹\n青霉素过敏：皮疹\n磺胺过敏：瘙痒"
NARRATIVE = "入院记录：患者主诉咳嗽。\n现病史：咳嗽三天。"

MATERIALS = [
    Material("外院处方.csv", EXTERNAL_RX, hint="处方"),
    Material("本院医嘱.csv", LOCAL_ORDER, hint="医嘱"),
    Material("检验.json", LAB_JSON, hint="检验"),
    Material("过敏史.txt", ALLERGY),
    Material("病历.txt", NARRATIVE),
]


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _config(*, threshold: float = 0.9, workers: int = 2) -> PipelineConfig:
    return PipelineConfig(
        thresholds=ThresholdConfig(bloat_threshold=threshold, fallback_ratio=1.0),
        workers=workers,
    )


def test_stage_order_and_triplet_fields(tmp_path: Path) -> None:
    store = OriginStore(tmp_path / "origins.sqlite3")
    result = run(MATERIALS, origin_store=store, config=_config())
    assert isinstance(result, PipelineResult)
    assert isinstance(result.steps_applied, list)
    assert isinstance(result.bytes_saved, int)
    assert isinstance(result.cache_keys, list)

    stages = [stage.stage for stage in result.stages]
    assert stages.index("route") < stages.index("reformat")
    assert stages.index("reformat") < stages.index("estimate")
    assert stages.index("estimate") < stages.index("decide")
    assert stages.count("route") == len(MATERIALS)
    assert stages[-1] in {"keep", "skip"}
    assert result.bytes_saved > 0, "外院处方的对齐空白应产生字节节省"


def test_triplet_values_are_consistent_with_store(tmp_path: Path) -> None:
    store = OriginStore(tmp_path / "origins.sqlite3")
    result = run(MATERIALS, origin_store=store, config=_config(threshold=0.1))
    assert result.cache_keys
    assert len(result.cache_keys) == len(set(result.cache_keys))
    assert any(step.startswith("offload:") for step in result.steps_applied)
    assert store.count() == len(result.cache_keys)


def test_failure_injection_aborts_without_payload_in_log(tmp_path: Path, monkeypatch) -> None:
    secret = "载荷机密-不可外泄"
    monkeypatch.setattr(
        pipeline,
        "reformat",
        lambda content, route: (_ for _ in ()).throw(RuntimeError(secret)),
    )
    capture = _Capture()
    logger = logging.getLogger("rxrec.engine.pipeline")
    logger.addHandler(capture)
    try:
        with pytest.raises(RxrecError) as raised:
            run(MATERIALS[:1], origin_store=OriginStore(tmp_path / "origins.sqlite3"))
    finally:
        logger.removeHandler(capture)
    assert secret not in str(raised.value)
    assert capture.messages
    assert any("RuntimeError" in message for message in capture.messages), "日志只留异常类型"
    for message in capture.messages:
        assert secret not in message


def test_estimator_exception_degrades_to_keep(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        pipeline,
        "estimate_for_route",
        lambda route, content: (_ for _ in ()).throw(ValueError("估测载荷不外泄")),
    )
    result = run(
        MATERIALS[:1],
        origin_store=OriginStore(tmp_path / "origins.sqlite3"),
        config=_config(threshold=0.9),
    )
    assert any(step.startswith("offload:") for step in result.steps_applied)
    assert any("异常" in stage.detail for stage in result.stages)


def test_parallel_twice_yields_equal_sets(tmp_path: Path) -> None:
    first = run(
        MATERIALS,
        origin_store=OriginStore(tmp_path / "first.sqlite3"),
        config=_config(threshold=0.2, workers=4),
    )
    second = run(
        MATERIALS,
        origin_store=OriginStore(tmp_path / "second.sqlite3"),
        config=_config(threshold=0.2, workers=4),
    )
    assert set(first.steps_applied) == set(second.steps_applied)
    assert set(first.cache_keys) == set(second.cache_keys)
    assert first.bytes_saved == second.bytes_saved


def test_worker_config_from_env() -> None:
    assert load_pipeline_config({"RXREC_BLOAT_THRESHOLD": "0.3", "RXREC_OFFLOAD_FALLBACK_RATIO": "1.0", "RXREC_WORKERS": "3"}).workers == 3
    missing = load_pipeline_config({})
    assert missing.workers >= 1
    assert "RXREC_WORKERS" in missing.defaults_used
