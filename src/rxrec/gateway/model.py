"""单一模型网关：业务层唯一允许接触的模型入口。

对外只暴露 :class:`ModelGateway` 与 :meth:`ModelGateway.structured_judgements`；
业务层不 import 任何厂商 SDK，只用 ``requests`` 走院内 OpenAI-compatible 端点。
凭据只从环境变量读；缺必需项点名报错；超时/连接失败/5xx 退避重试，仍不可达即
:class:`ModelUnavailableError`（由 CLI 最外层翻成一行中文错误并转降级）。

不可解析或 schema 违约的模型输出**不猜**：以 ``{"judgements": [], "failures": [...]}``
返回，调用方据此把相关条目判 ``undecidable``。
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

import jsonschema
import requests

from rxrec.config import (
    MODEL_API_KEY,
    MODEL_BASE_URL,
    MODEL_MAX_RETRIES,
    MODEL_NAME,
    MODEL_TIMEOUT_SECONDS,
    EnvSettings,
)
from rxrec.engine.errors import ConfigError, RxrecError
from rxrec.gateway.prompts import JUDGEMENTS_SCHEMA, UNDECIDABLE

#: 文档契约里的默认超时（秒）与最大重试次数
DEFAULT_TIMEOUT_SECONDS = 60
DEFAULT_MAX_RETRIES = 2
#: 退避上限（秒），避免长尾阻塞跑批
MAX_BACKOFF_SECONDS = 8

#: 模型端点三个必需项（缺哪个点名哪个）
REQUIRED_MODEL_ENV_VARS: tuple[str, ...] = (MODEL_BASE_URL, MODEL_API_KEY, MODEL_NAME)


class ModelUnavailableError(RxrecError):
    """模型端点不可达（超时 / 连接失败 / 5xx，重试耗尽）。

    对外只说类别与下一步，不携带底层异常消息或响应载荷——两者都不入日志。
    """

    def __init__(self, reason: str, *, attempts: int) -> None:
        super().__init__(
            "院内模型端点不可达，模型复核无法完成",
            hint="本批将以降级模式运行（仅规则判定），禁止写回；恢复后可用同一幂等键重跑",
        )
        self.reason = reason
        self.attempts = attempts


@dataclass
class CallMetadata:
    """一次模型调用的审计元数据（字段齐全，可写进 manifest 与 audit）。"""

    call_id: str
    model: str
    elapsed: float = 0.0
    retries: int = 0
    failure_reason: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "call_id": self.call_id,
            "model": self.model,
            "elapsed": self.elapsed,
            "retries": self.retries,
            "failure_reason": self.failure_reason,
        }

    def as_audit_entry(self) -> dict[str, object]:
        """落审计流水的字段契约（不额外扩展 export 模块）。"""
        entry = self.as_dict()
        entry["event"] = "model_call"
        return entry


def model_manifest_patch(
    metadata: CallMetadata,
    *,
    executed: bool = True,
    degraded: bool = False,
) -> dict[str, object]:
    """返回可合并进 ``manifest['model']`` 的调用字段。

    导出模块保持稳定 API 不改；调用方把本字典 update 到模型统计里即可，
    审计侧用 :meth:`CallMetadata.as_audit_entry`。
    """
    note = "模型复核已执行"
    if metadata.failure_reason:
        note = f"模型调用未产出可用结果（{metadata.failure_reason}），相关条目按 undecidable 处理"
    return {
        "calls": 1,
        "failures": 1 if metadata.failure_reason else 0,
        "executed": executed,
        "degraded": degraded,
        "call": metadata.as_dict(),
        "note": note,
    }


def _read_nonnegative_int(settings: EnvSettings, name: str, default: int) -> int:
    """读取可配置整数；空取默认，非法值点名报错。"""
    raw = settings.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(name, hint=f"{name} 必须是非负整数") from None
    if value < 0:
        raise ConfigError(name, hint=f"{name} 必须是非负整数")
    return value


def _failure(metadata: CallMetadata, reason: str, detail: str = "") -> dict[str, object]:
    """不可解析/校验失败时的统一返回：不猜、不产出 judgement。"""
    metadata.failure_reason = reason
    row: dict[str, object] = {"reason": reason, "verdict": UNDECIDABLE}
    if detail:
        row["detail"] = detail
    return {"judgements": [], "failures": [row]}


class ModelGateway:
    """业务层唯一的模型入口（真实外发调用在 :meth:`_post_once`）。"""

    def __init__(
        self,
        settings: EnvSettings | None = None,
        *,
        session: Any | None = None,
        sleep_func: Callable[[float], None] | None = None,
    ) -> None:
        self.settings = settings if settings is not None else EnvSettings.from_env()
        self.settings.require_all(
            REQUIRED_MODEL_ENV_VARS,
            hint="院内模型端点未完整配置，本批将以降级模式运行（仅规则判定）",
        )
        self.base_url = self.settings.require(MODEL_BASE_URL).rstrip("/")
        self.api_key = self.settings.require(MODEL_API_KEY)
        self.model_name = self.settings.require(MODEL_NAME)
        self.timeout_seconds = _read_nonnegative_int(
            self.settings, MODEL_TIMEOUT_SECONDS, DEFAULT_TIMEOUT_SECONDS
        )
        self.max_retries = _read_nonnegative_int(
            self.settings, MODEL_MAX_RETRIES, DEFAULT_MAX_RETRIES
        )
        # 测试通过 session= 注入协议替身；产品代码默认就是真实会话。
        self._session: Any = session if session is not None else requests.Session()
        self._sleep: Callable[[float], None] = sleep_func or time.sleep
        self.last_call: CallMetadata | None = None

    @property
    def endpoint(self) -> str:
        """OpenAI-compatible chat completions 端点（默认 URL 来自环境变量）。"""
        return f"{self.base_url}/chat/completions"

    def _post_once(self, body: dict[str, object]) -> Any:
        """真实外发调用：POST {MODEL_BASE_URL}/chat/completions。"""
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        return self._session.post(
            self.endpoint,
            json=body,
            headers=headers,
            timeout=self.timeout_seconds,
        )

    def build_request(
        self, prompt: str, context: str | dict | list
    ) -> dict[str, object]:
        """构造结构化请求体（system=契约提示词，user=原文材料）。"""
        if isinstance(context, str):
            context_text = context
        else:
            context_text = json.dumps(context, ensure_ascii=False, sort_keys=True)
        return {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": context_text},
            ],
            "response_format": {"type": "json_object"},
        }

    def _post_with_retries(
        self, body: dict[str, object], metadata: CallMetadata
    ) -> Any:
        """超时/连接失败/5xx 指数退避重试；4xx 不重试（配置问题重试无用）。"""
        attempt = 0
        while True:
            try:
                response = self._post_once(body)
            except requests.Timeout:
                category = "timeout"
            except requests.ConnectionError:
                category = "connection_failed"
            except requests.RequestException:
                category = "request_failed"
            else:
                status = getattr(response, "status_code", None)
                if isinstance(status, int) and 200 <= status < 300:
                    return response
                if isinstance(status, int) and 500 <= status:
                    category = "server_error"
                else:
                    metadata.failure_reason = f"http_{status}"
                    raise ModelUnavailableError(
                        metadata.failure_reason, attempts=attempt + 1
                    ) from None

            if attempt >= self.max_retries:
                metadata.failure_reason = category
                raise ModelUnavailableError(category, attempts=attempt + 1)
            metadata.retries += 1
            self._sleep(min(2**attempt, MAX_BACKOFF_SECONDS))
            attempt += 1

    def structured_judgements(
        self, prompt: str, context: str | dict | list
    ) -> dict[str, object]:
        """请求模型产出结构化判定，并做 schema 校验。

        网络层失败抛 :class:`ModelUnavailableError`；内容不可解析或 schema 违约时
        返回带 ``failures`` 的空结果，由调用方判 undecidable，不猜。
        """
        metadata = CallMetadata(
            call_id=f"MC-{uuid.uuid4().hex[:12]}",
            model=self.model_name,
        )
        self.last_call = metadata
        started = time.perf_counter()
        try:
            response = self._post_with_retries(self.build_request(prompt, context), metadata)
            try:
                payload = response.json()
            except (ValueError, TypeError, AttributeError):
                return _failure(metadata, "invalid_json")

            errors = list(jsonschema.Draft202012Validator(JUDGEMENTS_SCHEMA).iter_errors(payload))
            if errors:
                fields = sorted(
                    ".".join(str(part) for part in err.absolute_path) or "<root>"
                    for err in errors
                )
                return _failure(metadata, "schema_violation", ",".join(fields))
            return {"judgements": payload["judgements"], "failures": []}
        finally:
            metadata.elapsed = round(time.perf_counter() - started, 3)
            self.last_call = metadata


__all__ = [
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_TIMEOUT_SECONDS",
    "REQUIRED_MODEL_ENV_VARS",
    "CallMetadata",
    "ModelGateway",
    "ModelUnavailableError",
    "model_manifest_patch",
]
