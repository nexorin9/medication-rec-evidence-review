"""B 路本院 HIS 只读视图测试：映射、四类失败、写权限护栏、SQL 静态断言。"""

from __future__ import annotations

import sqlite3

import pytest

from rxrec.adapters.his_view import (
    ALLERGY_SQL,
    MEDICATION_ORDER_SQL,
    MODICATION_ORDER_SQL,
    ROUTE_HIS_VIEW,
    HisViewAdapter,
    assert_read_only_credentials,
    assert_read_only_sql,
    is_sqlite_dsn,
)
from rxrec.engine.errors import ConfigError, SourceUnavailableError

ENV = {
    "HIS_DB_DSN": ":memory:",
    "HIS_DB_USER": "readonly",
    "HIS_DB_PASSWORD": "pw",
}

ORDER_COLUMNS = (
    "drug_code", "drug_name", "generic_name", "spec", "strength", "dose_value",
    "dose_unit", "freq_code", "route", "start_date", "days", "source_org_code", "raw_text",
)

SAMPLE_ROW = (
    "XA01", "阿莫西林胶囊", "阿莫西林", "0.25g", "0.25g", "0.5", "g", "tid", "口服",
    "2026-11-18", "5", "EXT-037", "阿莫西林胶囊 0.25g tid",
)


def make_connection(*, extra_columns: tuple[str, ...] = (), omit_strength: bool = False) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    columns = list(ORDER_COLUMNS)
    if omit_strength:
        columns.remove("strength")
    columns.extend(extra_columns)
    declared = ", ".join(f"{column} TEXT" for column in columns)
    conn.execute(f"CREATE TABLE v_medication_order ({declared})")
    placeholders = ", ".join("?" for _ in columns)
    values = dict(zip(ORDER_COLUMNS, SAMPLE_ROW))
    values["legacy_code"] = "OLD-01"
    conn.execute(
        f"INSERT INTO v_medication_order ({', '.join(columns)}) VALUES ({placeholders})",
        tuple(values[column] for column in columns),
    )
    conn.execute("CREATE TABLE v_allergy_history (patient_ref TEXT, allergy_text TEXT, source_org_code TEXT, record_no TEXT)")
    conn.execute(
        "INSERT INTO v_allergy_history VALUES (?, ?, ?, ?)",
        ("PX-1", "青霉素过敏，皮疹史", "EXT-037", "1"),
    )
    conn.commit()
    return conn


class FailingConnector:
    def __init__(self, exc: BaseException) -> None:
        self.exc = exc

    def connect(self, _dsn: str):
        raise self.exc


def test_credentials_missing_names_variable() -> None:
    with pytest.raises(ConfigError) as excinfo:
        HisViewAdapter().fetch(env={"HIS_DB_USER": "readonly", "HIS_DB_PASSWORD": "pw"})
    assert "HIS_DB_DSN" in str(excinfo.value)


def test_sql_constants_are_select_only() -> None:
    assert MODICATION_ORDER_SQL == MEDICATION_ORDER_SQL
    for sql in (MODICATION_ORDER_SQL, ALLERGY_SQL):
        assert sql.strip().upper().startswith("SELECT")
        for keyword in ("INSERT", "UPDATE", "DELETE", "DROP"):
            assert keyword not in sql.upper(), f"SQL 不应含写关键字 {keyword}"
    assert_read_only_sql(MODICATION_ORDER_SQL)
    with pytest.raises(SourceUnavailableError):
        assert_read_only_sql("DELETE FROM v_medication_order")


def test_medication_and_allergy_mapping_with_injected_memory_db() -> None:
    conn = make_connection()
    result = HisViewAdapter().fetch(session=conn, env=ENV)
    conn.close()

    assert len(result.entries) == 2
    med, allergy = result.entries
    assert med.drug_code == "XA01"
    assert med.drug_name == "阿莫西林胶囊"
    assert med.generic_name == "阿莫西林"
    assert med.spec == "0.25g"
    assert med.strength == "0.25g"
    assert med.dose_value == "0.5"
    assert med.dose_unit == "g"
    assert med.freq_code == "tid"
    assert med.route == "口服"
    assert med.start_date == "2026-11-18"
    assert med.days == "5"
    assert med.source_org_code == "EXT-037"
    assert med.source_type == ROUTE_HIS_VIEW
    assert med.source_ref.file == "v_medication_order"
    assert med.source_ref.line_no == 1  # 视图结果集序号

    # 过敏自由文本原样进 raw_text，适配层不猜结构
    assert allergy.source_type == "allergy_history"
    assert "青霉素过敏，皮疹史" in allergy.raw_text
    assert allergy.drug_name == ""
    assert allergy.source_ref.file == "v_allergy_history"

    summary = result.sources[0]
    assert summary.usable is True
    assert summary.route == ROUTE_HIS_VIEW
    assert summary.parsed_rows == 1
    assert result.index.raw_line("v_medication_order", 1) == med.raw_text


def test_write_privilege_guard_rejects_credentials() -> None:
    for dsn, user in (
        (":memory:", "admin"),
        (":memory:", "root"),
        (":memory:", "sa"),
        ("/data/write/user.db", "reader"),
        ("file:rxrec.db?rw=1", "reader"),
    ):
        with pytest.raises(SourceUnavailableError) as excinfo:
            HisViewAdapter().fetch(env={"HIS_DB_DSN": dsn, "HIS_DB_USER": user, "HIS_DB_PASSWORD": "pw"})
        assert "写权限" in str(excinfo.value)
        assert "拒绝执行" in str(excinfo.value)

    # 直接调用护栏也可核对
    with pytest.raises(SourceUnavailableError):
        assert_read_only_credentials("file:rx.db?mode=rw", "reader")


def test_non_sqlite_dsn_fails_explicitly() -> None:
    assert is_sqlite_dsn(":memory:") is True
    assert is_sqlite_dsn("file:rx.db?mode=ro") is True
    assert is_sqlite_dsn("postgresql://reader@localhost/rx") is False

    with pytest.raises(SourceUnavailableError) as excinfo:
        HisViewAdapter().fetch(
            env={"HIS_DB_DSN": "postgresql://reader@localhost/rx", "HIS_DB_USER": "reader", "HIS_DB_PASSWORD": "pw"}
        )
    assert "驱动未接入本批" in str(excinfo.value)


def test_connect_failure_marks_source_unavailable() -> None:
    result = HisViewAdapter().fetch(
        session=FailingConnector(ConnectionError("connect refused")), env=ENV
    )
    assert result.entries == []
    assert result.sources[0].usable is False
    assert "连接失败" in result.sources[0].note
    assert "connect refused" not in result.sources[0].note  # 载荷不入日志


def test_auth_failure_and_readonly_permission_are_classified() -> None:
    auth = HisViewAdapter().fetch(
        session=FailingConnector(PermissionError("authentication failed")), env=ENV
    )
    assert auth.sources[0].usable is False
    assert "认证失败" in auth.sources[0].note

    readonly = HisViewAdapter().fetch(
        session=FailingConnector(sqlite3.OperationalError("attempt to write a readonly database")),
        env=ENV,
    )
    assert readonly.sources[0].usable is False
    assert "只读账号无写权限" in readonly.sources[0].note


def test_renamed_and_missing_view_columns_are_reported() -> None:
    conn = make_connection(extra_columns=("legacy_code",), omit_strength=True)
    result = HisViewAdapter().fetch(session=conn, env=ENV)
    conn.close()

    assert "legacy_code" in result.unmapped_fields
    assert "strength" in result.unmapped_fields
    codes = {warning.code for warning in result.warnings}
    assert {"unmapped_view_column", "missing_view_column"} <= codes
    # 未识别字段不丢：原文里保留
    assert "legacy_code=OLD-01" in result.entries[0].raw_text
    assert result.sources[0].usable is True
