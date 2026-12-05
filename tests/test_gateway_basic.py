"""ModelGateway 基础契约测试：配置、请求体、超时重试、调用元数据。"""

from __future__ import annotations

import json

import pytest
import requests

from rxrec.config import MODEL_API_KEY, MODEL_BASE_URL, MODEL_MAX_RETRIES, MODEL_NAME, MODEL_TIMEOUT_SECONDS, EnvSettings
from rxrec.engine.errors import ConfigError
from rxrec.gateway.model import ModelGateway, ModelUnavailableError, model_manifest_patch
from rxrec.gateway.prompts import PROMPT_NORMALIZE


def _settings(**overrides):
    """一份完整的模型环境快照；用 overrides 制造缺项或改默认值。"""
    values = {
        MODEL_BASE_URL: "https://model.example-hospital.local/v1/",
        MODEL_API_KEY: "test-key",
        MODEL_NAME: "院内归一模型",
    }
    values.update(overrides)
    return EnvSettings(values=values)


class _Response:
    """测试层协议替身：只有测试文件里出现，产品代码不带 localhost。"""

    def __init__(self, status_code: int = 200, payload=None) -> None:
        self.status_code = status_code
        self._payload = payload if payload is not None else {"judgements": []}

    def json(self):
        if isinstance(self._payload, ValueError):
            raise self._payload
        return self._payload


class _Session:
    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict] = []

    def post(self, url, *, json, headers, timeout):
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _gateway(session, settings=None):
    return ModelGateway(
        settings or _settings(),
        session=session,
        sleep_func=lambda _seconds: None,
    )


def test_missing_required_env_var_is_named() -> None:
    """缺 MODEL_API_KEY 时点名它，不给静默替身。"""
    values = {MODEL_BASE_URL: "https://model.example-hospital.local/v1", MODEL_NAME: "m"}
    with pytest.raises(ConfigError) as excinfo:
        ModelGateway(EnvSettings(values=values), session=_Session())
    assert excinfo.value.var_name == MODEL_API_KEY
    assert MODEL_API_KEY in str(excinfo.value)


def test_timeout_and_retries_use_configured_values() -> None:
    session = _Session(_Response())
    settings = _settings(**{MODEL_TIMEOUT_SECONDS: "7", MODEL_MAX_RETRIES: "3"})
    gateway = ModelGateway(settings, session=session, sleep_func=lambda _seconds: None)
    assert gateway.timeout_seconds == 7
    assert gateway.max_retries == 3
    gateway.structured_judgements(PROMPT_NORMALIZE, "原文行")
    assert session.calls[0]["timeout"] == 7


def test_optional_settings_defaults() -> None:
    gateway = _gateway(_Session())
    assert gateway.timeout_seconds == 60
    assert gateway.max_retries == 2


def test_structured_request_body_contract() -> None:
    """请求体：model 来自环境变量、system 是契约提示词、json_object 输出。"""
    session = _Session(_Response())
    gateway = _gateway(session)
    gateway.structured_judgements(PROMPT_NORMALIZE, {"source": "a.csv", "line_no": 3})
    call = session.calls[0]
    assert call["url"] == "https://model.example-hospital.local/v1/chat/completions"
    body = call["json"]
    assert body["model"] == "院内归一模型"
    assert body["messages"][0] == {"role": "system", "content": PROMPT_NORMALIZE}
    assert json.loads(body["messages"][1]["content"]) == {"source": "a.csv", "line_no": 3}
    assert body["response_format"] == {"type": "json_object"}
    assert call["headers"]["Authorization"] == "Bearer test-key"


def test_retries_on_timeout_then_succeeds() -> None:
    """两次超时后成功：调用三次，retries=2，指数退避不真实睡眠。"""
    waits: list[float] = []
    session = _Session(requests.Timeout("慢"), requests.Timeout("慢"), _Response())
    gateway = ModelGateway(
        _settings(**{MODEL_MAX_RETRIES: "2"}),
        session=session,
        sleep_func=waits.append,
    )
    result = gateway.structured_judgements(PROMPT_NORMALIZE, "原文行")
    assert result == {"judgements": [], "failures": []}
    assert len(session.calls) == 3
    assert waits == [1, 2]
    assert gateway.last_call is not None
    assert gateway.last_call.retries == 2


def test_retries_on_server_error_then_fails() -> None:
    session = _Session(
        _Response(status_code=503), _Response(status_code=502), _Response(status_code=500)
    )
    gateway = _gateway(session)
    with pytest.raises(ModelUnavailableError) as excinfo:
        gateway.structured_judgements(PROMPT_NORMALIZE, "原文行")
    assert excinfo.value.reason == "server_error"
    assert excinfo.value.attempts == 3
    assert len(session.calls) == 3
    assert gateway.last_call is not None
    assert gateway.last_call.failure_reason == "server_error"


def test_client_error_is_not_retried() -> None:
    session = _Session(_Response(status_code=401))
    gateway = _gateway(session)
    with pytest.raises(ModelUnavailableError) as excinfo:
        gateway.structured_judgements(PROMPT_NORMALIZE, "原文行")
    assert excinfo.value.reason == "http_401"
    assert len(session.calls) == 1


def test_unparseable_and_schema_invalid_are_failures_not_guesses() -> None:
    for payload, reason in (
        (ValueError("坏 JSON"), "invalid_json"),
        ({"unexpected": []}, "schema_violation"),
    ):
        gateway = _gateway(_Session(_Response(payload=payload)))
        result = gateway.structured_judgements(PROMPT_NORMALIZE, "原文行")
        assert result["judgements"] == []
        assert result["failures"][0]["reason"] == reason
        assert result["failures"][0]["verdict"] == "undecidable"


def test_call_metadata_fields_are_complete() -> None:
    """调用元数据齐全，可直接写进 manifest 与 audit。"""
    gateway = _gateway(_Session(_Response()))
    gateway.structured_judgements(PROMPT_NORMALIZE, "原文行")
    metadata = gateway.last_call
    assert metadata is not None
    data = metadata.as_dict()
    assert set(data) == {"call_id", "model", "elapsed", "retries", "failure_reason"}
    assert data["call_id"].startswith("MC-")
    assert data["model"] == "院内归一模型"
    assert data["elapsed"] >= 0
    assert metadata.as_audit_entry()["event"] == "model_call"
    patch = model_manifest_patch(metadata)
    assert patch["calls"] == 1
    assert patch["executed"] is True
    assert patch["degraded"] is False
    assert patch["call"] == data


def test_invalid_numeric_setting_is_named() -> None:
    with pytest.raises(ConfigError) as excinfo:
        _gateway(_Session(), _settings(**{MODEL_MAX_RETRIES: "two"}))
    assert excinfo.value.var_name == MODEL_MAX_RETRIES
