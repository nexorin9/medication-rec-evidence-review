"""A 路区域平台调阅测试：字段映射、错误码分类、超时与重试上限、未映射字段。

全程注入假 session，不连真实网络。
"""

from __future__ import annotations

import requests

import pytest

from rxrec.adapters.regional_http import (
    API_PATH,
    MAX_PAGES,
    MAX_RETRIES,
    ROUTE_REGIONAL_HTTP,
    RegionalHttpAdapter,
)
from rxrec.engine.errors import ConfigError

ENV = {
    "REGIONAL_RECORD_BASE_URL": "https://regional.example.test",
    "REGIONAL_RECORD_TOKEN": "token-for-tests",
}

SAMPLE = {
    "drug_code": "XA01",
    "drug_name": "阿莫西林胶囊",
    "generic_name": "阿莫西林",
    "spec": "0.25g",
    "strength": "0.25g",
    "dose_value": "0.5",
    "dose_unit": "g",
    "freq_code": "tid",
    "route": "口服",
    "start_date": "2026-11-18",
    "days": "5",
    "source_org_code": "EXT-037",
    "raw_text": "阿莫西林胶囊 0.25g tid",
}


class FakeResponse:
    def __init__(self, status_code: int = 200, payload: object = None) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> object:
        if self._payload is None:
            raise ValueError("no payload")
        return self._payload


class FakeSession:
    def __init__(self, *responses: object) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, object]] = []

    def get(self, url: str, *, params=None, headers=None, timeout=None):
        self.calls.append(
            {"url": url, "params": dict(params or {}), "headers": dict(headers or {}), "timeout": timeout}
        )
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def test_credentials_missing_names_the_variable() -> None:
    with pytest.raises(ConfigError) as excinfo:
        RegionalHttpAdapter().fetch("PX-1", env={"REGIONAL_RECORD_TOKEN": "t"})
    assert "REGIONAL_RECORD_BASE_URL" in str(excinfo.value)

    with pytest.raises(ConfigError) as excinfo:
        RegionalHttpAdapter().fetch("PX-1", env={"REGIONAL_RECORD_BASE_URL": "https://x.test"})
    assert "REGIONAL_RECORD_TOKEN" in str(excinfo.value)


def test_success_maps_all_thirteen_fields_and_records_anchor() -> None:
    session = FakeSession(FakeResponse(200, {"records": [dict(SAMPLE)], "next_from": ""}))
    result = RegionalHttpAdapter().fetch("PX-2026-0011", "2026-11-18", session=session, env=ENV)

    assert session.calls[0]["url"] == "https://regional.example.test" + API_PATH
    assert session.calls[0]["params"] == {"patient_ref": "PX-2026-0011", "from": "2026-11-18"}
    assert session.calls[0]["headers"]["Authorization"] == "Bearer token-for-tests"

    assert len(result.entries) == 1
    entry = result.entries[0]
    assert entry.drug_code == "XA01"
    assert entry.drug_name == "阿莫西林胶囊"
    assert entry.generic_name == "阿莫西林"
    assert entry.spec == "0.25g"
    assert entry.strength == "0.25g"
    assert entry.dose_value == "0.5"
    assert entry.dose_unit == "g"
    assert entry.freq_code == "tid"
    assert entry.route == "口服"
    assert entry.start_date == "2026-11-18"
    assert entry.days == "5"
    assert entry.source_org_code == "EXT-037"
    assert entry.source_type == ROUTE_REGIONAL_HTTP
    assert entry.source_ref.file == ROUTE_REGIONAL_HTTP
    assert entry.source_ref.line_no == 1  # 接口记录序号（1 起）

    summary = result.sources[0]
    assert summary.usable is True
    assert summary.route == ROUTE_REGIONAL_HTTP
    assert summary.parsed_rows == 1
    assert "共取 1 页" in summary.note
    assert result.index.raw_line(ROUTE_REGIONAL_HTTP, 1) == entry.raw_text


@pytest.mark.parametrize("status", [401, 403])
def test_auth_failure_marks_source_unusable(status: int) -> None:
    session = FakeSession(FakeResponse(status, {}))
    result = RegionalHttpAdapter().fetch("PX-1", session=session, env=ENV)
    assert result.entries == []
    assert result.sources[0].usable is False
    assert str(status) in result.sources[0].note
    assert "认证失败" in result.sources[0].note
    assert len(session.calls) == 1  # 认证失败不重试


def test_404_means_no_records_not_a_failure() -> None:
    session = FakeSession(FakeResponse(404, {}))
    result = RegionalHttpAdapter().fetch("PX-1", session=session, env=ENV)
    assert result.entries == []
    assert result.sources[0].usable is True
    assert "无记录" in result.sources[0].note


@pytest.mark.parametrize("status", [500, 503])
def test_5xx_retries_twice_then_marks_unavailable(status: int) -> None:
    session = FakeSession(*[FakeResponse(status, {}) for _ in range(MAX_RETRIES + 1)])
    result = RegionalHttpAdapter().fetch("PX-1", session=session, env=ENV)
    assert len(session.calls) == MAX_RETRIES + 1
    assert result.sources[0].usable is False
    assert str(status) in result.sources[0].note
    assert f"重试 {MAX_RETRIES} 次" in result.sources[0].note


def test_timeout_retries_twice_then_marks_unavailable() -> None:
    session = FakeSession(*[requests.exceptions.Timeout("timeout") for _ in range(MAX_RETRIES + 1)])
    result = RegionalHttpAdapter().fetch("PX-1", session=session, env=ENV)
    assert len(session.calls) == MAX_RETRIES + 1
    assert result.sources[0].usable is False
    assert "超时" in result.sources[0].note


def test_transient_5xx_then_success_stops_retrying() -> None:
    session = FakeSession(
        FakeResponse(500, {}),
        FakeResponse(200, {"records": [dict(SAMPLE)], "next_from": ""}),
    )
    result = RegionalHttpAdapter().fetch("PX-1", session=session, env=ENV)
    assert len(session.calls) == 2
    assert len(result.entries) == 1
    assert result.sources[0].usable is True


def test_unmapped_and_missing_fields_are_recorded_without_loss() -> None:
    record = dict(SAMPLE)
    del record["strength"]              # 字段缺失
    record["medication_name"] = "旧系统药名"  # 字段改名/新增
    session = FakeSession(FakeResponse(200, {"records": [record], "next_from": ""}))
    result = RegionalHttpAdapter().fetch("PX-1", session=session, env=ENV)

    assert "strength" in result.unmapped_fields
    assert "medication_name" in result.unmapped_fields
    codes = {warning.code for warning in result.warnings}
    assert {"missing_response_field", "unmapped_response_field"} <= codes
    assert all(warning.level.value == "warning" for warning in result.warnings)
    # 未识别字段不丢：原文里保留键值
    assert "medication_name=旧系统药名" in result.entries[0].raw_text


def test_pagination_advances_by_batch_day_until_empty_page() -> None:
    session = FakeSession(
        FakeResponse(200, {"records": [dict(SAMPLE)], "next_from": "2026-11-19"}),
        FakeResponse(200, {"records": [], "next_from": ""}),
    )
    result = RegionalHttpAdapter().fetch("PX-1", "2026-11-18", session=session, env=ENV)
    assert [call["params"].get("from") for call in session.calls] == ["2026-11-18", "2026-11-19"]
    assert len(result.entries) == 1
    assert result.sources[0].usable is True


def test_page_limit_fails_explicitly() -> None:
    responses = [
        FakeResponse(200, {"records": [dict(SAMPLE)], "next_from": f"2026-11-{19 + i:02d}"})
        for i in range(MAX_PAGES)
    ]
    session = FakeSession(*responses)
    with pytest.raises(Exception) as excinfo:
        RegionalHttpAdapter().fetch("PX-1", session=session, env=ENV)
    assert str(MAX_PAGES) in str(excinfo.value)
