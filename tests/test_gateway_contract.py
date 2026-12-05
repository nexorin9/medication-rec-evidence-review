"""网关契约测试：请求/响应、超时与错误语义、调用元数据、降级门禁。

协议替身只在本测试文件里出现；产品代码的默认会话是真实 requests.Session。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import requests
from click.testing import CliRunner

from rxrec.adapters.file_drop import FileDropAdapter, InboxMeta
from rxrec.config import MODEL_MAX_RETRIES, EnvSettings
from rxrec.engine.errors import RxrecError
from rxrec.gateway.degrade import (
    NORMALIZATION_MARKER,
    assert_not_degraded,
    cli_summary_line,
    degraded_from_package,
    degradation_header,
    idempotency_key_for,
    mark_normalization_not_executed,
    payload_fingerprint,
    run_with_fallback,
)
from rxrec.gateway.model import ModelGateway, ModelUnavailableError, model_manifest_patch
from rxrec.gateway.prompts import PROMPT_NORMALIZE
from rxrec.rules.engine import evaluate_findings

PROJECT_ROOT = Path(__file__).resolve().parents[1]
INBOX = PROJECT_ROOT / "tests" / "samples" / "inbox"


@pytest.fixture()
def batch():
    return FileDropAdapter(INBOX, InboxMeta.load(INBOX)).fetch()


def _settings(**overrides):
    values = {
        "MODEL_BASE_URL": "https://model.example-hospital.local/v1",
        "MODEL_API_KEY": "test-key",
        "MODEL_NAME": "院内归一模型",
    }
    values.update(overrides)
    return EnvSettings(values=values)


class _Response:
    def __init__(self, payload=None, status_code: int = 200) -> None:
        self._payload = {"judgements": []} if payload is None else payload
        self.status_code = status_code

    def json(self):
        return self._payload


class _Session:
    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        self.calls = []
        self._last = None

    def post(self, url, *, json, headers, timeout):
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        # outcomes 用尽后重复最后一个：重试语义由产品代码负责，替身只需保证
        # 每次重试拿到相同结果，最终以 ModelUnavailableError 收尾而不是 IndexError。
        if self.outcomes:
            self._last = self.outcomes.pop(0)
        outcome = self._last
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _gateway(session, **settings):
    return ModelGateway(
        _settings(**settings), session=session, sleep_func=lambda _seconds: None
    )


def test_structured_request_and_response_roundtrip() -> None:
    """请求体字段齐全，响应按 schema 解析成 judgements。"""
    item = {
        "source": "外院处方_脱敏样例.xlsx",
        "line_no": 6,
        "drug_normalized": "阿莫西林",
        "issue_type": "cross_org_duplicate",
        "severity": "high",
        "candidate_basis_id": "C1",
        "reason": "通用名一致",
        "confidence": 0.9,
        "needs_manual_review": True,
    }
    session = _Session(_Response(payload={"judgements": [item]}))
    result = _gateway(session).structured_judgements(PROMPT_NORMALIZE, "原文行")
    assert result == {"judgements": [item], "failures": []}
    body = session.calls[0]["json"]
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][0]["role"] == "system"
    assert body["messages"][1]["role"] == "user"


def test_timeout_semantics() -> None:
    """超时按配置次数退避重试，耗尽抛模型不可达；退避不真实睡眠。"""
    waits: list[float] = []
    session = _Session(requests.Timeout("慢"), requests.Timeout("慢"))
    gateway = ModelGateway(
        _settings(**{MODEL_MAX_RETRIES: "1"}),
        session=session,
        sleep_func=waits.append,
    )
    with pytest.raises(ModelUnavailableError) as excinfo:
        gateway.structured_judgements(PROMPT_NORMALIZE, "原文行")
    assert excinfo.value.reason == "timeout"
    assert len(session.calls) == 2
    assert waits == [1]
    assert gateway.last_call.retries == 1


def test_error_semantics_cover_5xx_and_bad_payload() -> None:
    gateway_5xx = _gateway(_Session(_Response(status_code=503)))
    with pytest.raises(ModelUnavailableError) as excinfo:
        gateway_5xx.structured_judgements(PROMPT_NORMALIZE, "原文行")
    assert "模型端点不可达" in str(excinfo.value)

    gateway_bad = _gateway(_Session(_Response(payload={"oops": 1})))
    result = gateway_bad.structured_judgements(PROMPT_NORMALIZE, "原文行")
    assert result["judgements"] == []
    assert result["failures"][0]["verdict"] == "undecidable"


def test_call_metadata_four_fields_and_audit_interfaces() -> None:
    """元数据四字段齐全，且能写进 manifest 与 audit。"""
    gateway = _gateway(_Session(_Response()))
    gateway.structured_judgements(PROMPT_NORMALIZE, "原文行")
    data = gateway.last_call.as_dict()
    for field in ("call_id", "model", "elapsed", "retries"):
        assert field in data
    assert "failure_reason" in data
    assert gateway.last_call.as_audit_entry()["call_id"] == data["call_id"]
    assert model_manifest_patch(gateway.last_call)["call"] == data


def test_degradation_header_and_summary_line() -> None:
    assert "模型复核未执行" in degradation_header()
    assert "仅规则判定" in degradation_header()
    assert "模型复核未执行" in cli_summary_line(True)
    assert "模型复核未执行" not in cli_summary_line(False)


def test_assert_not_degraded_rejects_and_allows() -> None:
    with pytest.raises(RxrecError) as excinfo:
        assert_not_degraded(True)
    assert "禁止写回" in str(excinfo.value)
    assert_not_degraded(False)


def test_degraded_run_marks_findings_undecidable(batch) -> None:
    """降级只跑确定性规则；依赖归一的 finding 改判 undecidable 并留标记。"""
    original = evaluate_findings(batch)
    assert original and all(f.verdict == "flagged" for f in original)

    result = run_with_fallback(batch, degraded=True)
    assert result.degraded is True
    assert "模型复核未执行" in result.header
    assert len(result.findings) == len(original)
    for finding in result.findings:
        assert finding.verdict == "undecidable"
        assert NORMALIZATION_MARKER in finding.suggestion_draft
        assert finding.review_status == "待人工判断"
    # 确定性身份不变：恢复后重跑仍是同一条 finding
    assert payload_fingerprint(result.findings) == payload_fingerprint(original)


def test_model_unavailable_triggers_degrade_not_crash(batch) -> None:
    session = _Session(requests.ConnectionError("断连"))
    gateway = _gateway(session)
    result = run_with_fallback(batch, gateway=gateway, prompt=PROMPT_NORMALIZE, context="原文行")
    assert result.degraded is True
    assert result.findings[0].verdict == "undecidable"
    assert result.failures[0]["reason"] == "model_unavailable"


def test_recovered_run_does_not_change_deterministic_identity(batch) -> None:
    """模型恢复后重跑同批：只多候选注释，同一 finding_id 与同一幂等键。"""
    item = {
        "source": "本院医嘱导出.csv",
        "line_no": 2,
        "drug_normalized": "阿莫西林",
        "issue_type": "cross_org_duplicate",
        "severity": "high",
        "candidate_basis_id": "C1",
        "reason": "通用名一致，可作为候选依据",
        "confidence": 0.7,
        "needs_manual_review": True,
    }
    gateway = _gateway(_Session(_Response(payload={"judgements": [item]})))
    degraded = run_with_fallback(batch, degraded=True)
    recovered = run_with_fallback(batch, gateway=gateway, prompt=PROMPT_NORMALIZE, context="原文行")
    assert recovered.degraded is False
    assert [f.finding_id for f in recovered.findings] == [f.finding_id for f in degraded.findings]
    assert payload_fingerprint(recovered.findings) == payload_fingerprint(degraded.findings)
    assert any("模型候选" in f.suggestion_draft for f in recovered.findings)
    assert idempotency_key_for("PX-1", "B-1") == idempotency_key_for("PX-1", "B-1")
    assert len(idempotency_key_for("PX-1", "B-1")) == 64


def test_degraded_from_package_reads_manifest(tmp_path: Path) -> None:
    assert degraded_from_package(tmp_path) is True  # 无清单：保守禁写回
    (tmp_path / "manifest.json").write_text(
        json.dumps({"model": {"degraded": True}}, ensure_ascii=False), encoding="utf-8"
    )
    assert degraded_from_package(tmp_path) is True
    (tmp_path / "manifest.json").write_text(
        json.dumps({"model": {"degraded": False}}, ensure_ascii=False), encoding="utf-8"
    )
    assert degraded_from_package(tmp_path) is False
    (tmp_path / "review_table.csv").write_text(degradation_header() + "\n", encoding="utf-8")
    assert degraded_from_package(tmp_path) is True


def test_cli_group_still_translates_domain_error(tmp_path: Path) -> None:
    """扩展子命令不影响最外层错误翻译。"""
    from rxrec.cli.main import main

    result = CliRunner().invoke(main, ["assemble", "--inbox", str(tmp_path / "none"), "--out", str(tmp_path / "out")])
    assert result.exit_code != 0
    assert "Error:" in result.output
    assert "Traceback" not in result.output
