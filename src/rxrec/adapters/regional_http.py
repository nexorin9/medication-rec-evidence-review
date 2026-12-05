"""A 路取数：区域平台用药记录调阅（只读 GET）。

调用契约见 docs/cli.md：

* ``GET {REGIONAL_RECORD_BASE_URL}/api/v1/regional-medication-records``
* ``Authorization: Bearer $REGIONAL_RECORD_TOKEN``
* 13 字段映射；凭据只从环境变量读，缺失即点名报错，绝不退回 localhost 替身。

失败按类处置：401/403 认证失败、404 无记录、5xx/超时退避重试不超过 2 次后
标来源不可用并继续；响应字段缺失或改名进 ``unmapped_fields`` 并出 warning，
原文字段一律进 ``raw_text`` 留痕，不丢字段。
"""

from __future__ import annotations

import re
import time
from typing import Any, Mapping

import requests

from rxrec.adapters.base import (
    AdapterContract,
    BatchParseResult,
    MedicationEntry,
    ParseLevel,
    ParseWarning,
    SourceRef,
    SourceSummary,
)
from rxrec.config import EnvSettings, REGIONAL_RECORD_BASE_URL, REGIONAL_RECORD_TOKEN
from rxrec.engine.errors import ParseError

#: 取数通道代号（与 manifest 的 routes 清单一致）
ROUTE_REGIONAL_HTTP = "regional_http"

#: 接口路径（相对 REGIONAL_RECORD_BASE_URL）
API_PATH = "/api/v1/regional-medication-records"

#: 分页硬上限：超过即显式失败，不静默截断
MAX_PAGES = 100

#: 单次请求超时（秒）
DEFAULT_TIMEOUT_SECONDS = 10.0

#: 退避重试次数（不含首次请求），上限 2
MAX_RETRIES = 2

#: 退避等待秒数（短小以便测试，真实环境可按部署调整）
RETRY_BACKOFF_SECONDS: tuple[float, ...] = (0.01, 0.02)

#: 13 个契约字段的远程键别名（字段名变化不致丢数据，未知键另留痕）
FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "drug_code": ("drug_code", "药品编码", "医保编码"),
    "drug_name": ("drug_name", "药品名称", "药品"),
    "generic_name": ("generic_name", "通用名", "药品通用名"),
    "spec": ("spec", "规格", "药品规格"),
    "strength": ("strength", "规格含量", "含量"),
    "dose_value": ("dose_value", "单次剂量", "每次剂量", "剂量"),
    "dose_unit": ("dose_unit", "剂量单位", "单位"),
    "freq_code": ("freq_code", "频次", "给药频次", "用法频次"),
    "route": ("route", "给药途径", "给药方式", "途径"),
    "start_date": ("start_date", "开立时间", "开始时间"),
    "days": ("days", "疗程", "疗程天"),
    "source_org_code": ("source_org_code", "机构编码", "来源机构"),
    "raw_text": ("raw_text", "原文"),
}

#: 远程键 → 契约字段名
REMOTE_KEY_TO_FIELD: dict[str, str] = {
    alias: canonical for canonical, aliases in FIELD_ALIASES.items() for alias in aliases
}

#: 需要逐字段核对的 13 个字段（raw_text 单独保留原文，不参与值比对）
MAPPED_FIELDS: tuple[str, ...] = tuple(name for name in FIELD_ALIASES if name != "raw_text")

_NUMERIC_PATTERN = re.compile(r"^[0-9]+(\.[0-9]+)?$")


def _settings(env: EnvSettings | Mapping[str, str] | None) -> EnvSettings:
    """把注入的 env 归一为 EnvSettings；None 时读真实环境变量。"""
    if env is None:
        return EnvSettings.from_env()
    if isinstance(env, EnvSettings):
        return env
    return EnvSettings(values={str(key): str(value) for key, value in env.items()})


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).strip()


def _is_timeout(exc: BaseException) -> bool:
    """判定是否为超时类异常（含 requests 与内建 TimeoutError）。"""
    name = type(exc).__name__.lower()
    return "timeout" in name or isinstance(exc, TimeoutError)


def _raw_text_of(record: Mapping[str, object]) -> str:
    """用整条记录合成原文；显式原文优先，未知字段一律追加留痕。"""
    explicit = _text(record.get("raw_text"))
    others = [
        f"{key}={_text(value)}"
        for key, value in record.items()
        if key != "raw_text" and _text(value)
    ]
    if explicit:
        return " | ".join([explicit, *others]) if others else explicit
    return " | ".join(others)


class RegionalHttpAdapter(AdapterContract):
    """区域平台调阅适配器。"""

    def fetch(
        self,
        patient_ref: str,
        from_date: str | None = None,
        *,
        session: Any | None = None,
        env: EnvSettings | Mapping[str, str] | None = None,
    ) -> BatchParseResult:
        """按患者假名分批调阅；返回统一结构，不可用时给出带原因的来源摘要。"""
        settings = _settings(env)
        base_url = settings.require(REGIONAL_RECORD_BASE_URL).rstrip("/")
        settings.require(REGIONAL_RECORD_TOKEN)  # 缺失即 ConfigError 点名
        token = settings.get(REGIONAL_RECORD_TOKEN)
        http = session if session is not None else requests

        url = f"{base_url}{API_PATH}"
        headers = {"Authorization": f"Bearer {token}"}

        result = BatchParseResult()
        current_from = from_date or ""
        sequence = 0
        pages = 0
        org_code = ""
        note = ""
        usable = True

        seen_warnings: set[tuple[str, str]] = set()

        for pages in range(1, MAX_PAGES + 1):
            params: dict[str, str] = {"patient_ref": patient_ref}
            if current_from:
                params["from"] = current_from

            response, failure = self._get(http, url, params, headers)
            if failure is not None:
                usable = False
                note = failure
                break

            status = int(getattr(response, "status_code", 0))
            if status in (401, 403):
                usable = False
                note = f"HTTP {status} 认证失败"
                break
            if status == 404:
                note = "HTTP 404 无记录"
                break
            if status >= 400:
                usable = False
                note = f"HTTP {status} 请求失败"
                break

            try:
                payload = response.json()
            except (ValueError, TypeError):
                usable = False
                note = "响应不是合法 JSON（未回显载荷）"
                break
            if not isinstance(payload, Mapping):
                usable = False
                note = "响应结构不是对象（未回显载荷）"
                break

            records = payload.get("records") or []
            if not isinstance(records, (list, tuple)):
                usable = False
                note = "响应 records 不是数组（未回显载荷）"
                break
            if not records:
                break

            for record in records:
                if not isinstance(record, Mapping):
                    self._warn_once(
                        result, seen_warnings, "unmapped_response_field", "非对象记录",
                        "接口返回了非对象记录，未解析该字段内容",
                    )
                    continue
                entry = self._record_to_entry(record, sequence + 1, result, seen_warnings)
                sequence += 1
                result.entries.append(entry)
                result.index.add(ROUTE_REGIONAL_HTTP, sequence, entry.raw_text)
                if not org_code and entry.source_org_code:
                    org_code = entry.source_org_code

            next_from = _text(payload.get("next_from"))
            if not next_from:
                break
            current_from = next_from
        else:
            # 连续 MAX_PAGES 页都有下一页：显式失败，不静默截断
            raise ParseError(
                f"区域平台分页超过上限 {MAX_PAGES} 页，已中止以免漏取记录",
                hint="请缩小 from 区间后重跑",
            )

        if usable and not note:
            note = f"共取 {pages} 页，{sequence} 条记录"
        elif usable and note == "HTTP 404 无记录":
            note += f"（共取 {pages} 页）"

        summary = SourceSummary(
            source=ROUTE_REGIONAL_HTTP,
            source_org_code=org_code or "UNKNOWN_ORG",
            source_org_name="区域平台",
            source_type=ROUTE_REGIONAL_HTTP,
            route=ROUTE_REGIONAL_HTTP,
            physical_rows=sequence,
            parsed_rows=sequence,
            noise_rows=0,
            usable=usable,
            note=note,
        )
        result.sources.append(summary)
        return result

    def _get(
        self,
        http: Any,
        url: str,
        params: dict[str, str],
        headers: dict[str, str],
    ) -> tuple[Any | None, str | None]:
        """发起 GET；5xx/超时退避重试不超过 MAX_RETRIES 次。"""
        last_reason = ""
        for attempt in range(MAX_RETRIES + 1):
            if attempt:
                time.sleep(RETRY_BACKOFF_SECONDS[attempt - 1])
            try:
                response = http.get(
                    url, params=params, headers=headers, timeout=DEFAULT_TIMEOUT_SECONDS
                )
            except Exception as exc:  # 只记异常类型，不记载荷
                last_reason = (
                    "接口超时" if _is_timeout(exc) else f"请求异常（{type(exc).__name__}）"
                )
                continue
            status = int(getattr(response, "status_code", 0))
            if status >= 500:
                last_reason = f"HTTP {status}"
                continue
            return response, None
        return None, f"{last_reason}，退避重试 {MAX_RETRIES} 次后仍失败"

    def _warn_once(
        self,
        result: BatchParseResult,
        seen: set[tuple[str, str]],
        code: str,
        field: str,
        message: str,
        line_no: int | None = None,
    ) -> None:
        key = (code, field)
        if key in seen:
            return
        seen.add(key)
        if field not in result.unmapped_fields:
            result.unmapped_fields.append(field)
        result.warnings.append(
            ParseWarning(
                level=ParseLevel.WARNING,
                source=ROUTE_REGIONAL_HTTP,
                code=code,
                message=f"字段 {field}：{message}",
                line_no=line_no,
            )
        )

    def _record_to_entry(
        self,
        record: Mapping[str, object],
        line_no: int,
        result: BatchParseResult,
        seen: set[tuple[str, str]],
    ) -> MedicationEntry:
        values: dict[str, str] = {}
        unknown: list[str] = []
        for key, value in record.items():
            canonical = REMOTE_KEY_TO_FIELD.get(key)
            if canonical is None:
                unknown.append(key)
                self._warn_once(
                    result, seen, "unmapped_response_field", key,
                    "响应字段未纳入统一结构，原文已保留在 raw_text", line_no,
                )
                continue
            if canonical == "raw_text":
                continue
            values[canonical] = _text(value)

        for field in MAPPED_FIELDS:
            if field not in values:
                self._warn_once(
                    result, seen, "missing_response_field", field,
                    "响应字段缺失，按空值处理且原文已留痕", line_no,
                )

        start_date = values.get("start_date", "")
        days = values.get("days", "")
        if _NUMERIC_PATTERN.fullmatch(days):
            days = str(int(float(days)))

        return MedicationEntry(
            drug_code=values.get("drug_code", ""),
            drug_name=values.get("drug_name", ""),
            generic_name=values.get("generic_name", ""),
            spec=values.get("spec", ""),
            strength=values.get("strength", ""),
            dose_value=values.get("dose_value", ""),
            dose_unit=values.get("dose_unit", ""),
            freq_code=values.get("freq_code", "").lower(),
            route=values.get("route", ""),
            start_date=start_date,
            days=days,
            source_org_code=values.get("source_org_code", "") or "UNKNOWN_ORG",
            source_type=ROUTE_REGIONAL_HTTP,
            raw_text=_raw_text_of(record),
            source_ref=SourceRef(file=ROUTE_REGIONAL_HTTP, line_no=line_no),
        )


__all__ = [
    "ROUTE_REGIONAL_HTTP",
    "API_PATH",
    "MAX_PAGES",
    "MAX_RETRIES",
    "FIELD_ALIASES",
    "MAPPED_FIELDS",
    "RegionalHttpAdapter",
]
