"""B 路取数：本院 HIS 只读视图。

只读纪律（docs/cli.md）：

* SQL 常量以 ``SELECT`` 开头，静态断言不含任何写操作关键字；
* 凭据 ``HIS_DB_DSN / HIS_DB_USER / HIS_DB_PASSWORD`` 只从环境变量读；
* 连接串或账号出现写权限迹象即拒绝执行；非 sqlite DSN 因驱动未接入本批而显式失败；
* 过敏史自由文本原样进 ``raw_text`` 散文支线，不在适配层猜结构。
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any, Mapping

from rxrec.adapters.base import (
    AdapterContract,
    BatchParseResult,
    MedicationEntry,
    ParseLevel,
    ParseWarning,
    SourceRef,
    SourceSummary,
)
from rxrec.config import EnvSettings, HIS_DB_DSN, HIS_DB_PASSWORD, HIS_DB_USER
from rxrec.engine.errors import SourceUnavailableError

#: 取数通道代号
ROUTE_HIS_VIEW = "his_view"

#: 视图名（行号锚点口径：视图结果集序号，1 起）
MEDICATION_VIEW = "v_medication_order"
ALLERGY_VIEW = "v_allergy_history"

#: 医嘱视图只读查询（字面量以 SELECT 开头，只含 SELECT）
MODICATION_ORDER_SQL = (
    "SELECT drug_code, drug_name, generic_name, spec, strength, dose_value, dose_unit, "
    "freq_code, route, start_date, days, source_org_code, raw_text FROM v_medication_order"
)
#: 拼写正确的别名，与上面同一条 SQL
MEDICATION_ORDER_SQL = MODICATION_ORDER_SQL

#: 过敏史视图只读查询；自由文本原样取回，不解析
ALLERGY_SQL = (
    "SELECT patient_ref, allergy_text, source_org_code, record_no FROM v_allergy_history"
)

#: 视图列改名/缺失时的只读兜底查询（仍是 SELECT，用于按实际列名留痕，不丢行）
MEDICATION_ORDER_FALLBACK_SQL = "SELECT * FROM v_medication_order"
ALLERGY_FALLBACK_SQL = "SELECT * FROM v_allergy_history"

#: 写操作关键字：出现在 SQL 常量中即视为护栏被破坏
_WRITE_SQL_KEYWORDS: tuple[str, ...] = ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "MERGE", "CREATE")

#: 连接串/账号中的写权限迹象（按词元匹配，避免误伤正常单词）
_WRITE_ACCOUNT_MARKERS: frozenset[str] = frozenset(
    {"write", "writable", "readwrite", "rw", "admin", "root", "sa", "dba", "owner", "superuser"}
)

#: 视图列名 → 契约字段名（兼容常见的中文列名）
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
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

COLUMN_TO_FIELD: dict[str, str] = {
    alias: canonical for canonical, aliases in COLUMN_ALIASES.items() for alias in aliases
}

MAPPED_FIELDS: tuple[str, ...] = tuple(name for name in COLUMN_ALIASES if name != "raw_text")

_NUMERIC_PATTERN = re.compile(r"^[0-9]+(\.[0-9]+)?$")
_SCHEME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")


def assert_read_only_sql(sql: str) -> None:
    """静态护栏：SQL 必须以 SELECT 开头且不含写关键字。"""
    stripped = sql.strip().upper()
    if not stripped.startswith("SELECT"):
        raise SourceUnavailableError("只读视图 SQL 必须以 SELECT 开头", source=ROUTE_HIS_VIEW)
    for keyword in _WRITE_SQL_KEYWORDS:
        if re.search(rf"\b{keyword}\b", stripped):
            raise SourceUnavailableError(
                f"只读视图 SQL 含写关键字 {keyword}，拒绝执行", source=ROUTE_HIS_VIEW
            )


assert_read_only_sql(MODICATION_ORDER_SQL)
assert_read_only_sql(ALLERGY_SQL)
assert_read_only_sql(MEDICATION_ORDER_FALLBACK_SQL)
assert_read_only_sql(ALLERGY_FALLBACK_SQL)


def _settings(env: EnvSettings | Mapping[str, str] | None) -> EnvSettings:
    if env is None:
        return EnvSettings.from_env()
    if isinstance(env, EnvSettings):
        return env
    return EnvSettings(values={str(key): str(value) for key, value in env.items()})


def assert_read_only_credentials(dsn: str, user: str) -> None:
    """连接串或账号出现写权限迹象即拒绝执行。"""
    blob = f"{dsn} {user}".lower()
    tokens = set(re.findall(r"[a-z]+", blob))
    markers = tokens & _WRITE_ACCOUNT_MARKERS
    if "rw=1" in blob or "rw=true" in blob:
        markers = markers | {"rw=1"}
    if markers:
        raise SourceUnavailableError(
            "连接串或账号带写权限迹象（" + "、".join(sorted(markers)) + "），拒绝执行只读取数",
            source=ROUTE_HIS_VIEW,
        )


def is_sqlite_dsn(dsn: str) -> bool:
    """本批只接入 sqlite3 驱动；:memory: 与文件路径可用，其余 DSN 需另接驱动。"""
    if dsn == ":memory:" or dsn.startswith("file:"):
        return True
    return _SCHEME_PATTERN.match(dsn) is None


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).strip()


def _classify_db_error(exc: BaseException) -> str:
    """只按类型与关键词归类，不回显异常载荷。"""
    name = type(exc).__name__
    lowered = f"{name} {exc}".lower()
    if any(word in lowered for word in ("auth", "login", "credential", "password", "denied")):
        return "认证失败"
    if any(word in lowered for word in ("readonly", "read-only", "attempt to write")):
        return "只读账号无写权限"
    if "connect" in lowered and "no such column" not in lowered:
        return "连接失败"
    return f"查询失败（{name}）"


def _raw_text_of(columns: list[str], row: Any) -> str:
    """逐列拼原文；过敏自由文本因此原样保留，不在适配层猜结构。"""
    return " | ".join(
        f"{column}={_text(value)}"
        for column, value in zip(columns, row)
        if _text(value)
    )


class HisViewAdapter(AdapterContract):
    """本院 HIS 只读视图适配器。"""

    def fetch(
        self,
        *,
        session: Any | None = None,
        env: EnvSettings | Mapping[str, str] | None = None,
    ) -> BatchParseResult:
        settings = _settings(env)
        dsn = settings.require(HIS_DB_DSN)
        user = settings.require(HIS_DB_USER)
        settings.require(HIS_DB_PASSWORD)
        assert_read_only_credentials(dsn, user)

        if not is_sqlite_dsn(dsn):
            # 不静默跳过、不造本地替身：显式失败
            raise SourceUnavailableError(
                "HIS 视图驱动未接入本批（非 sqlite DSN），显式失败不静默降级",
                source=ROUTE_HIS_VIEW,
                hint="本批只接入 sqlite3 只读查询，请接入对应驱动后重跑",
            )

        result = BatchParseResult()
        reasons: list[str] = []
        owns_connection = False
        if session is not None and hasattr(session, "connect"):
            connect = session.connect
        elif session is not None:
            connect = lambda _dsn: session  # 测试注入的只读连接
        else:
            connect = sqlite3.connect
            owns_connection = True

        connection = None
        try:
            try:
                connection = connect(dsn)
            except Exception as exc:
                reasons.append(_classify_db_error(exc))
                connection = None

            if connection is not None:
                seen: set[tuple[str, str]] = set()
                self._read_medication(connection, result, seen, reasons)
                self._read_allergy(connection, result, reasons)
        finally:
            if owns_connection and connection is not None and hasattr(connection, "close"):
                connection.close()

        usable = not reasons
        note = ""
        if reasons:
            note = "；".join(dict.fromkeys(reasons))
        else:
            note = (
                f"{MEDICATION_VIEW} {len([e for e in result.entries if e.source_type == ROUTE_HIS_VIEW])} 条；"
                f"{ALLERGY_VIEW} {len([e for e in result.entries if e.source_type == 'allergy_history'])} 条自由文本"
            )
        summary = SourceSummary(
            source=ROUTE_HIS_VIEW,
            source_org_code=self._org_of(result) or "LOCAL",
            source_org_name="本院",
            source_type=ROUTE_HIS_VIEW,
            route=ROUTE_HIS_VIEW,
            physical_rows=len(result.entries),
            parsed_rows=len([e for e in result.entries if e.source_type == ROUTE_HIS_VIEW]),
            noise_rows=len([e for e in result.entries if e.source_type == "allergy_history"]),
            usable=usable,
            note=note,
        )
        result.sources.append(summary)
        return result

    @staticmethod
    def _org_of(result: BatchParseResult) -> str:
        for entry in result.entries:
            if entry.source_org_code and entry.source_type == ROUTE_HIS_VIEW:
                return entry.source_org_code
        return ""

    @staticmethod
    def _query(connection: Any, sql: str) -> tuple[list[str], list[Any]]:
        """执行一条只读查询，返回 (列名, 行集合)。"""
        assert_read_only_sql(sql)
        cursor = connection.execute(sql)
        columns = [description[0] for description in (cursor.description or [])]
        return columns, list(cursor.fetchall())

    def _read_medication(
        self,
        connection: Any,
        result: BatchParseResult,
        seen: set[tuple[str, str]],
        reasons: list[str],
    ) -> None:
        try:
            columns, rows = self._query(connection, MEDICATION_ORDER_SQL)
        except Exception as exc:
            # 列改名/缺失：用只读 SELECT * 兜底，按实际列名留痕，不丢行
            try:
                columns, rows = self._query(connection, MEDICATION_ORDER_FALLBACK_SQL)
                result.warnings.append(
                    ParseWarning(
                        level=ParseLevel.WARNING,
                        source=ROUTE_HIS_VIEW,
                        code="view_schema_drift",
                        message="医嘱视图列名与契约不一致，已按实际列名读取并在 unmapped_fields 留痕",
                    )
                )
            except Exception:
                reasons.append(_classify_db_error(exc))
                return

        for offset, row in enumerate(rows, start=1):
            record: dict[str, object] = dict(zip(columns, row))
            entry = self._to_entry(record, columns, offset, result, seen)
            result.entries.append(entry)
            result.index.add(MEDICATION_VIEW, offset, entry.raw_text)

    def _to_entry(
        self,
        record: Mapping[str, object],
        columns: list[str],
        line_no: int,
        result: BatchParseResult,
        seen: set[tuple[str, str]],
    ) -> MedicationEntry:
        values: dict[str, str] = {}
        for column, value in record.items():
            canonical = COLUMN_TO_FIELD.get(column)
            if canonical is None:
                self._warn_once(result, seen, "unmapped_view_column", column, line_no)
                continue
            if canonical == "raw_text":
                continue
            values[canonical] = _text(value)
        for field in MAPPED_FIELDS:
            if field not in values:
                self._warn_once(result, seen, "missing_view_column", field, line_no)

        days = values.get("days", "")
        if _NUMERIC_PATTERN.fullmatch(days):
            days = str(int(float(days)))

        explicit_raw = values.get("raw_text", "")
        extras = [
            f"{column}={_text(record.get(column))}"
            for column in columns
            if column not in COLUMN_TO_FIELD and _text(record.get(column))
        ]
        raw_text = (
            " | ".join([explicit_raw, *extras])
            if explicit_raw
            else _raw_text_of(columns, [record.get(column) for column in columns])
        )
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
            start_date=values.get("start_date", ""),
            days=days,
            source_org_code=values.get("source_org_code", "") or "LOCAL",
            source_type=ROUTE_HIS_VIEW,
            raw_text=raw_text,
            source_ref=SourceRef(file=MEDICATION_VIEW, line_no=line_no),
        )

    def _read_allergy(
        self,
        connection: Any,
        result: BatchParseResult,
        reasons: list[str],
    ) -> None:
        try:
            columns, rows = self._query(connection, ALLERGY_SQL)
        except Exception as exc:
            try:
                columns, rows = self._query(connection, ALLERGY_FALLBACK_SQL)
            except Exception:
                reasons.append(_classify_db_error(exc))
                return

        for offset, row in enumerate(rows, start=1):
            record: dict[str, object] = dict(zip(columns, row))
            raw = _raw_text_of(columns, row)
            entry = MedicationEntry(
                source_org_code=_text(record.get("source_org_code")) or "LOCAL",
                source_type="allergy_history",
                raw_text=raw,
                source_ref=SourceRef(file=ALLERGY_VIEW, line_no=offset),
            )
            result.entries.append(entry)
            result.index.add(ALLERGY_VIEW, offset, raw)

    @staticmethod
    def _warn_once(
        result: BatchParseResult,
        seen: set[tuple[str, str]],
        code: str,
        field: str,
        line_no: int,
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
                source=ROUTE_HIS_VIEW,
                code=code,
                message=(
                    f"视图字段 {field} 未纳入统一结构，原文已保留在 raw_text"
                    if code == "unmapped_view_column"
                    else f"视图字段 {field} 缺失，按空值处理"
                ),
                line_no=line_no,
            )
        )


__all__ = [
    "ROUTE_HIS_VIEW",
    "MEDICATION_VIEW",
    "ALLERGY_VIEW",
    "MODICATION_ORDER_SQL",
    "MEDICATION_ORDER_SQL",
    "ALLERGY_SQL",
    "MEDICATION_ORDER_FALLBACK_SQL",
    "ALLERGY_FALLBACK_SQL",
    "COLUMN_ALIASES",
    "assert_read_only_sql",
    "assert_read_only_credentials",
    "is_sqlite_dsn",
    "HisViewAdapter",
]
