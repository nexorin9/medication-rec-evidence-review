"""写回客户端测试：请求头/幂等键、请求体逐字段、回执解析、缺凭据、失败分类。"""

from __future__ import annotations

import json
from typing import Any

import pytest
import requests

from rxrec.config import PHARMACY_BASE_URL, PHARMACY_TOKEN, EnvSettings
from rxrec.engine.errors import ConfigError
from rxrec.findings.model import Finding
from rxrec.store.batches import idempotency_key
from rxrec.writeback.pharmacy import (
    EVIDENCE_REF_FIELDS,
    OUTCOME_BUSINESS_ERROR,
    OUTCOME_SUCCESS,
    OUTCOME_TIMEOUT,
    RECEIPT_FIELDS,
    REVIEW_STATUS_VALUES,
    WRITEBACK_BODY_FIELDS,
    WRITEBACK_FINDING_FIELDS,
    WRITEBACK_PATH,
    WRITEBACK_ROOT_FIELDS,
    BodyFieldError,
    ReceiptError,
    build_submission_body,
    parse_receipt,
    submit_review,
)

PATIENT = "PX-2026-0011"
BATCH = "B-20261118-01"
BASE_URL = "https://pharmacy.example-hospital.local"
TOKEN = "pharmacy-token-abc"


def settings() -> EnvSettings:
    return EnvSettings(values={PHARMACY_BASE_URL: BASE_URL, PHARMACY_TOKEN: TOKEN})


def checked(n: int = 1, status: str = "已确认") -> list[dict[str, Any]]:
    return [
        {
            "drug_code": f"CODE-{index}",
            "issue_type": "cross_org_duplicate",
            "severity": "high",
            "basis_rule_id": f"C{index}",
            "evidence_refs": [
                {"source": "外院处方.xlsx", "line_no": index + 3, "field": "药名", "excerpt": "阿莫西林"}
            ],
            "review_status": status,
            "suggestion_draft": "请核对跨机构重复给药",
        }
        for index in range(n)
    ]


class FakeResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeSession:
    def __init__(self, response: FakeResponse | Exception) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"url": url, **kwargs})
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def good_receipt(**overrides: str) -> dict[str, Any]:
    receipt = {
        "receipt_no": "R-20261118-0001",
        "receipt_status": "accepted",
        "server_time": "2026-11-18T10:20:30",
    }
    receipt.update(overrides)
    return receipt


# --------------------------------------------------------------------------
# 请求头与幂等键
# --------------------------------------------------------------------------


def test_request_url_headers_and_idempotency_key() -> None:
    session = FakeSession(FakeResponse(good_receipt()))
    result = submit_review(checked(), PATIENT, BATCH, session=session, env=settings())

    assert result.ok and result.outcome == OUTCOME_SUCCESS
    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["url"] == f"{BASE_URL}{WRITEBACK_PATH}"
    assert call["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert call["headers"]["Idempotency-Key"] == idempotency_key(PATIENT, BATCH)
    assert call["headers"]["Content-Type"] == "application/json"
    assert "timeout" in call


def test_default_path_uses_real_requests_session_not_injected_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    """产品路径：不传 session 时用 requests.Session().post 真实外发。"""
    fake = FakeSession(FakeResponse(good_receipt()))
    monkeypatch.setattr(requests, "Session", lambda: fake)
    result = submit_review(checked(), PATIENT, BATCH, env=settings())
    assert result.ok
    assert len(fake.calls) == 1
    assert fake.calls[0]["url"].startswith("https://")


def test_payload_is_json_body_not_query_string() -> None:
    session = FakeSession(FakeResponse(good_receipt()))
    submit_review(checked(), PATIENT, BATCH, session=session, env=settings())
    call = session.calls[0]
    assert "json" in call and call["json"]["patient_ref"] == PATIENT
    assert "?" not in call["url"]


# --------------------------------------------------------------------------
# 请求体字段逐项与常量同源
# --------------------------------------------------------------------------


def test_body_fields_match_constants_item_by_item() -> None:
    body = build_submission_body(checked(2), PATIENT, BATCH)
    assert set(body) == set(WRITEBACK_ROOT_FIELDS)
    assert "findings" in WRITEBACK_BODY_FIELDS
    assert len(body["findings"]) == 2, "body 条数必须等于勾选条数"
    for item in body["findings"]:
        assert set(item) == set(WRITEBACK_FINDING_FIELDS)
        assert all(name in WRITEBACK_BODY_FIELDS for name in item)
        assert item["review_status"] in REVIEW_STATUS_VALUES
        assert set(item["evidence_refs"][0]) == set(EVIDENCE_REF_FIELDS)


def test_dropped_extra_fields_and_unchecked_status_rejected() -> None:
    item = checked()[0]
    item["internal_note"] = "不得外发"
    body = build_submission_body([item], PATIENT, BATCH)
    assert "internal_note" not in body["findings"][0]
    assert "finding_id" not in body["findings"][0]

    with pytest.raises(BodyFieldError, match="取值域"):
        build_submission_body(checked(1, "待确认"), PATIENT, BATCH)


def test_finding_object_with_pharmacist_status_can_be_body() -> None:
    finding = Finding(
        issue_type="cross_org_duplicate",
        severity="high",
        basis_rule_id="C1",
        basis_file="basis.html",
        basis_title="处方审核规范",
        basis_doc="国卫办医发〔2018〕14号",
        basis_clause="第十五条（一）5",
        basis_excerpt="是否有重复给药",
        drug_code="X",
        drug_name="阿莫西林胶囊",
        generic_name="阿莫西林",
        source_org_codes=["EXT-037"],
        evidence_refs=[],
        review_status="已确认",
    )
    body = build_submission_body([finding], PATIENT, BATCH)
    assert set(body["findings"][0]) == set(WRITEBACK_FINDING_FIELDS)


def test_empty_checked_list_is_rejected() -> None:
    with pytest.raises(BodyFieldError, match="禁止提交空复核单"):
        submit_review([], PATIENT, BATCH, session=FakeSession(FakeResponse(good_receipt())), env=settings())


# --------------------------------------------------------------------------
# 回执解析
# --------------------------------------------------------------------------


def test_parse_receipt_extracts_three_required_fields() -> None:
    receipt = parse_receipt(good_receipt(extra="kept-in-extras"))
    assert receipt.as_dict() == {
        "receipt_no": "R-20261118-0001",
        "receipt_status": "accepted",
        "server_time": "2026-11-18T10:20:30",
    }
    assert receipt.extras["extra"] == "kept-in-extras"


@pytest.mark.parametrize("missing", RECEIPT_FIELDS)
def test_parse_receipt_missing_field_raises(missing: str) -> None:
    payload = good_receipt()
    del payload[missing]
    with pytest.raises(ReceiptError) as excinfo:
        parse_receipt(payload)
    assert missing in excinfo.value.missing


def test_submit_missing_receipt_field_is_not_swallowed() -> None:
    session = FakeSession(FakeResponse({"receipt_no": "R-1", "receipt_status": "accepted"}))
    with pytest.raises(ReceiptError, match="server_time"):
        submit_review(checked(), PATIENT, BATCH, session=session, env=settings())


# --------------------------------------------------------------------------
# 缺凭据点名
# --------------------------------------------------------------------------


@pytest.mark.parametrize("missing_var", [PHARMACY_BASE_URL, PHARMACY_TOKEN])
def test_missing_credential_names_the_variable(missing_var: str) -> None:
    values = {PHARMACY_BASE_URL: BASE_URL, PHARMACY_TOKEN: TOKEN}
    del values[missing_var]
    with pytest.raises(ConfigError) as excinfo:
        submit_review(checked(), PATIENT, BATCH, session=FakeSession(FakeResponse(good_receipt())), env=EnvSettings(values=values))
    assert missing_var in str(excinfo.value)
    assert excinfo.value.var_name == missing_var


def test_no_local_placeholder_in_default_url() -> None:
    """默认端点只来自环境变量，不含替身地址字面量。"""
    session = FakeSession(FakeResponse(good_receipt()))
    submit_review(checked(), PATIENT, BATCH, session=session, env=settings())
    assert "127.0.0.1" not in session.calls[0]["url"]
    assert "localhost" not in session.calls[0]["url"]
    assert json.dumps(session.calls[0]["headers"]).find("replace-me") == -1


# --------------------------------------------------------------------------
# 失败分类（含超时进入重试载荷）
# --------------------------------------------------------------------------


def test_business_error_code_is_returned_without_retry() -> None:
    session = FakeSession(
        FakeResponse({"error_code": "RX_V04", "error_message": "患者标识不匹配"}, status_code=422)
    )
    result = submit_review(checked(), PATIENT, BATCH, session=session, env=settings())
    assert result.outcome == OUTCOME_BUSINESS_ERROR
    assert result.error_code == "RX_V04"
    assert "患者标识不匹配" in result.message
    assert result.needs_retry is False


def test_timeout_returns_retryable_result_and_payload() -> None:
    session = FakeSession(requests.Timeout("timeout"))
    result = submit_review(checked(), PATIENT, BATCH, session=session, env=settings())
    assert result.outcome == OUTCOME_TIMEOUT
    assert result.needs_retry is True
    assert result.retry_payload is not None
    assert result.retry_payload["patient_ref"] == PATIENT
