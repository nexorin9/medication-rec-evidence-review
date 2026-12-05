"""药学工作站写回客户端：真实 POST、幂等键、回执解析、失败分类。

外发纪律：

* 端点与令牌只从 ``EnvSettings``（环境变量）读；缺哪项报哪项，不退回任何本地替身；
* ``session`` 只在测试中注入，产品路径用 ``requests.Session()`` 真实外发；
* 请求体只含药师勾选项，字段规范与 docs/cli.md 的 ``WRITEBACK_BODY_FIELDS`` 同源；
* 载荷与令牌不写日志；回执缺字段抛 ``ReceiptError``，不吞、不猜。

失败分类以结构化结果返回，交由重试队列处理：
业务错误码（不重试）、超时（重试）、部分成功（未收条目重试）、幂等重投（同回执号不重复记账）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import requests

from rxrec.config import PHARMACY_BASE_URL, PHARMACY_TOKEN, EnvSettings
from rxrec.engine.errors import RxrecError
from rxrec.findings.model import Finding
from rxrec.store.batches import BatchLedger, idempotency_key, payload_fingerprint

#: 写回路径（相对 PHARMACY_BASE_URL）
WRITEBACK_PATH = "/api/v1/medication-reconciliation-reviews"

#: body 字段规范（与 docs/cli.md 逐项同源；前 3 项为根字段，其余为 finding 字段）
WRITEBACK_BODY_FIELDS: tuple[str, ...] = (
    "patient_ref",
    "batch_ref",
    "findings",
    "drug_code",
    "issue_type",
    "severity",
    "basis_rule_id",
    "evidence_refs",
    "review_status",
    "suggestion_draft",
)
WRITEBACK_ROOT_FIELDS: tuple[str, ...] = WRITEBACK_BODY_FIELDS[:3]
WRITEBACK_FINDING_FIELDS: tuple[str, ...] = WRITEBACK_BODY_FIELDS[3:]
EVIDENCE_REF_FIELDS: tuple[str, ...] = ("source", "line_no", "field", "excerpt")

#: 药师可勾选的复核状态取值域（固定三值）
REVIEW_STATUS_VALUES: tuple[str, ...] = ("已确认", "需修改", "不适用")

#: 回执必需字段
RECEIPT_FIELDS: tuple[str, ...] = ("receipt_no", "receipt_status", "server_time")

#: 失败分类取值
OUTCOME_SUCCESS = "success"
OUTCOME_BUSINESS_ERROR = "business_error"
OUTCOME_TIMEOUT = "timeout"
OUTCOME_PARTIAL_SUCCESS = "partial_success"
OUTCOME_IDEMPOTENT_REPLAY = "idempotent_replay"

#: 默认网络超时（秒）；非凭据，可用构造参数覆盖
DEFAULT_TIMEOUT_SECONDS = 30


class ReceiptError(RxrecError):
    """回执缺字段：失败即中止，不吞、不伪造回执号。"""

    def __init__(self, missing: Sequence[str]) -> None:
        names = "、".join(missing)
        super().__init__(
            f"写回回执缺字段：{names}",
            hint="回执必须含 receipt_no / receipt_status / server_time，缺一即判失败",
        )
        self.missing = tuple(missing)


class BodyFieldError(RxrecError):
    """勾选项字段不合规：复核状态不在取值域，或字段缺失。"""

    def __init__(self, message: str) -> None:
        super().__init__(message, hint="只发药师勾选项，review_status 限 已确认/需修改/不适用")


@dataclass(frozen=True)
class Receipt:
    """解析后的回执（只含必需三字段与原始附加信息）。"""

    receipt_no: str
    receipt_status: str
    server_time: str
    extras: Mapping[str, Any] = field(default_factory=dict, repr=False)

    def as_dict(self) -> dict[str, str]:
        return {
            "receipt_no": self.receipt_no,
            "receipt_status": self.receipt_status,
            "server_time": self.server_time,
        }


@dataclass
class WritebackResult:
    """一次写回的结构化结果（不抛异常，交重试队列处理）。"""

    outcome: str
    ok: bool
    needs_retry: bool = False
    receipt: Receipt | None = None
    error_code: str = ""
    message: str = ""
    accepted_indices: list[int] = field(default_factory=list)
    rejected_indices: list[int] = field(default_factory=list)
    rejected_items: list[dict[str, Any]] = field(default_factory=list)
    #: 需要重放的载荷（部分成功时只含未收条目，已收条目不再重发）
    retry_payload: dict[str, Any] | None = None

    @property
    def receipt_no(self) -> str:
        return self.receipt.receipt_no if self.receipt is not None else ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "ok": self.ok,
            "needs_retry": self.needs_retry,
            "receipt": self.receipt.as_dict() if self.receipt is not None else None,
            "error_code": self.error_code,
            "message": self.message,
            "accepted_indices": list(self.accepted_indices),
            "rejected_indices": list(self.rejected_indices),
            "rejected_items": list(self.rejected_items),
            "retry_payload": self.retry_payload,
        }


def _as_mapping(item: Any) -> dict[str, Any]:
    """Finding 对象与字典统一成字段字典。"""
    if isinstance(item, Finding):
        return item.as_dict()
    if isinstance(item, Mapping):
        return dict(item)
    raise BodyFieldError("勾选项既不是 Finding 也不是字典，拒绝写回")


def build_finding_body(item: Any) -> dict[str, Any]:
    """把一条勾选项裁成 docs/cli.md 规定的字段集合。"""
    raw = _as_mapping(item)
    status = str(raw.get("review_status") or "")
    if status not in REVIEW_STATUS_VALUES:
        raise BodyFieldError(f"复核状态 {status!r} 不在取值域，只有药师勾选项才能写回")
    body: dict[str, Any] = {}
    for name in WRITEBACK_FINDING_FIELDS:
        if name not in raw:
            raise BodyFieldError(f"勾选项缺字段 {name}，拒绝写回")
        body[name] = raw[name]
    body["evidence_refs"] = [
        {key: ref[key] for key in EVIDENCE_REF_FIELDS if key in ref}
        for ref in body["evidence_refs"]
    ]
    return body


def build_submission_body(
    findings_checked: Sequence[Any],
    patient_ref: str,
    batch_ref: str,
) -> dict[str, Any]:
    """组装请求体：根字段 + 逐项裁剪后的勾选项（条数不增不减）。"""
    if not patient_ref or not batch_ref:
        raise BodyFieldError("patient_ref 与 batch_ref 不能为空")
    findings = [build_finding_body(item) for item in findings_checked]
    payload: dict[str, Any] = {}
    for name in WRITEBACK_ROOT_FIELDS:
        if name == "findings":
            payload[name] = findings
        elif name == "patient_ref":
            payload[name] = patient_ref
        elif name == "batch_ref":
            payload[name] = batch_ref
    return payload


def _missing_receipt_fields(payload: Mapping[str, Any]) -> list[str]:
    """回执三字段中缺失（或空白）的字段名，顺序与 RECEIPT_FIELDS 一致。"""
    return [name for name in RECEIPT_FIELDS if not str(payload.get(name) or "").strip()]


def parse_receipt(payload: Mapping[str, Any]) -> Receipt:
    """解析回执必需三字段；缺任一字段抛 ReceiptError。"""
    missing = _missing_receipt_fields(payload)
    if missing:
        raise ReceiptError(missing)
    extras = {key: value for key, value in payload.items() if key not in RECEIPT_FIELDS}
    return Receipt(
        receipt_no=str(payload["receipt_no"]),
        receipt_status=str(payload["receipt_status"]),
        server_time=str(payload["server_time"]),
        extras=extras,
    )


def item_fingerprint(item: Mapping[str, Any]) -> str:
    """单条勾选项指纹，用于部分成功时定位被拒条目。"""
    return payload_fingerprint(item)


def _resolve_indices(
    rejected_items: Sequence[Mapping[str, Any]],
    body_findings: Sequence[Mapping[str, Any]],
) -> list[int]:
    """把服务端回传的被拒条目映射回请求体下标（按载荷指纹匹配）。"""
    index_by_key = {item_fingerprint(item): index for index, item in enumerate(body_findings)}
    indices: list[int] = []
    for item in rejected_items:
        index = index_by_key.get(item_fingerprint(item))
        if index is not None and index not in indices:
            indices.append(index)
    if not indices and len(rejected_items) == len(body_findings):
        # 服务端回传的条目与请求体逐项对应但字段被改写时，按位置兜底。
        indices = list(range(len(body_findings)))
    return indices


def _business_error(payload: Mapping[str, Any], status_code: int) -> WritebackResult:
    code = str(payload.get("error_code") or payload.get("code") or f"HTTP_{status_code}")
    message = str(
        payload.get("error_message")
        or payload.get("message")
        or payload.get("error")
        or "药学工作站拒绝本次提交"
    )
    return WritebackResult(
        outcome=OUTCOME_BUSINESS_ERROR,
        ok=False,
        needs_retry=False,
        error_code=code,
        message=message,
    )


def _timeout_result(message: str, retry_payload: Mapping[str, Any] | None = None) -> WritebackResult:
    return WritebackResult(
        outcome=OUTCOME_TIMEOUT,
        ok=False,
        needs_retry=True,
        message=message,
        retry_payload=dict(retry_payload) if retry_payload is not None else None,
    )


def _record_pending(
    ledger: BatchLedger | None,
    patient_ref: str,
    batch_ref: str,
    body: Mapping[str, Any],
    operator: str,
) -> None:
    """写回失败标 pending_writeback（台账占位，不产生第二份复核单）。"""
    if ledger is not None:
        ledger.mark_pending_writeback(
            patient_ref=patient_ref,
            batch_ref=batch_ref,
            payload=body,
            operator=operator,
        )


def submit_review(
    findings_checked: Sequence[Any],
    patient_ref: str,
    batch_ref: str,
    *,
    session: requests.Session | Any = None,
    env: EnvSettings | None = None,
    ledger: BatchLedger | None = None,
    operator: str = "",
    timeout: int | None = None,
) -> WritebackResult:
    """向药学工作站提交勾选后的复核单。

    ``session`` 仅供测试注入；产品路径用 ``requests.Session()`` 真实外发。
    凭据缺失抛 ``ConfigError`` 并点名变量；回执缺字段抛 ``ReceiptError``。
    其余失败以 ``WritebackResult`` 返回，由重试队列决定下一步。
    """
    settings = env if env is not None else EnvSettings.from_env()
    base_url = settings.require(PHARMACY_BASE_URL)
    token = settings.require(PHARMACY_TOKEN)
    if not findings_checked:
        raise BodyFieldError("没有药师勾选项，禁止提交空复核单")

    key = idempotency_key(patient_ref, batch_ref)
    body = build_submission_body(findings_checked, patient_ref, batch_ref)
    url = f"{base_url.rstrip('/')}{WRITEBACK_PATH}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Idempotency-Key": key,
        "Content-Type": "application/json",
    }
    active_session = session if session is not None else requests.Session()
    try:
        # 真实外发：默认走 requests.Session().post，端点只来自环境变量。
        response = active_session.post(
            url,
            json=body,
            headers=headers,
            timeout=timeout or DEFAULT_TIMEOUT_SECONDS,
        )
    except requests.Timeout:
        result = _timeout_result("写回超时，转退避重试队列", body)
        _record_pending(ledger, patient_ref, batch_ref, body, operator)
        return result
    except requests.RequestException:
        result = _timeout_result("写回连接失败，转退避重试队列", body)
        _record_pending(ledger, patient_ref, batch_ref, body, operator)
        return result

    try:
        payload = response.json()
    except ValueError:
        if 500 <= response.status_code:
            result = _timeout_result(f"服务端 {response.status_code}，转退避重试队列", body)
            _record_pending(ledger, patient_ref, batch_ref, body, operator)
            return result
        return _business_error({}, response.status_code)
    if not isinstance(payload, Mapping):
        return _business_error({}, response.status_code)

    # 业务错误码优判（含 200 携带 error_code 与 409 幂等冲突两种形态）。
    has_error_code = bool(payload.get("error_code") or payload.get("code"))
    missing_receipt = _missing_receipt_fields(payload)
    has_receipt = not missing_receipt
    if has_error_code and not has_receipt:
        return _business_error(payload, response.status_code)

    if missing_receipt:
        # 成功响应缺回执字段：不吞、不伪造，直接点名缺失字段抛 ReceiptError。
        if 200 <= response.status_code < 300:
            raise ReceiptError(missing_receipt)

        # 非业务错误的失败：5xx 重试，4xx 回报错误码。
        if response.status_code >= 500 or response.status_code == 408 or response.status_code == 429:
            result = _timeout_result(f"服务端 {response.status_code}，转退避重试队列", body)
            _record_pending(ledger, patient_ref, batch_ref, body, operator)
            return result
        return _business_error(payload, response.status_code)

    receipt = parse_receipt(payload)
    replay_flag = bool(
        payload.get("idempotent_replayed")
        or response.status_code == 409
        or (ledger is not None and ledger.by_receipt(receipt.receipt_no) is not None)
    )
    if replay_flag:
        return WritebackResult(
            outcome=OUTCOME_IDEMPOTENT_REPLAY,
            ok=True,
            receipt=receipt,
            message="幂等重投：沿用同一回执号，不重复记账",
        )

    rejected = list(payload.get("rejected") or [])
    accepted = list(payload.get("accepted") or [])
    if rejected:
        rejected_indices = _resolve_indices(rejected, body["findings"])
        if "rejected_indices" in payload:
            rejected_indices = [int(i) for i in payload["rejected_indices"]]
        accepted_indices = [
            index
            for index in range(len(body["findings"]))
            if index not in set(rejected_indices)
        ]
        retry_body = {
            **body,
            "findings": [body["findings"][index] for index in rejected_indices],
        }
        result = WritebackResult(
            outcome=OUTCOME_PARTIAL_SUCCESS,
            ok=False,
            needs_retry=True,
            receipt=receipt,
            message="部分成功：已收条目不再重发，未收条目留队列",
            accepted_indices=accepted_indices,
            rejected_indices=rejected_indices,
            rejected_items=[dict(item) for item in rejected],
            retry_payload=retry_body,
        )
        _record_pending(ledger, patient_ref, batch_ref, retry_body, operator)
        return result

    if ledger is not None:
        ledger.finalize(
            patient_ref=patient_ref,
            batch_ref=batch_ref,
            payload=body,
            receipt_no=receipt.receipt_no,
            operator=operator,
        )
    return WritebackResult(
        outcome=OUTCOME_SUCCESS,
        ok=True,
        receipt=receipt,
        accepted_indices=list(range(len(body["findings"]))),
        message="写回成功",
    )


__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "EVIDENCE_REF_FIELDS",
    "OUTCOME_BUSINESS_ERROR",
    "OUTCOME_IDEMPOTENT_REPLAY",
    "OUTCOME_PARTIAL_SUCCESS",
    "OUTCOME_SUCCESS",
    "OUTCOME_TIMEOUT",
    "RECEIPT_FIELDS",
    "REVIEW_STATUS_VALUES",
    "WRITEBACK_BODY_FIELDS",
    "WRITEBACK_FINDING_FIELDS",
    "WRITEBACK_PATH",
    "WRITEBACK_ROOT_FIELDS",
    "BodyFieldError",
    "Receipt",
    "ReceiptError",
    "WritebackResult",
    "build_finding_body",
    "build_submission_body",
    "item_fingerprint",
    "parse_receipt",
    "submit_review",
]
