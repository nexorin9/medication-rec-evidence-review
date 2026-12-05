"""幂等键与批次台账：一次提交只产生一份复核单。

幂等键算法与 docs/cli.md 同源：``sha256(patient_ref + "|" + batch_ref)``，
六十四位小写十六进制，与写回请求头 ``Idempotency-Key`` 同值。拼接前每段中的
``|`` 转义为 ``%7C``，保证段内竖线不与分隔符粘连；普通值（不含竖线）不转义，
键与文档算法逐字一致。

台账是本地 SQLite 账本，记录每个幂等键对应的复核单状态、回执号、提交时间、
操作人和载荷指纹（规范化 JSON 的 SHA-256）：

* 同一幂等键、同一载荷指纹 → 返回同一回执号，表内行数不变；
* 同一幂等键、不同载荷指纹 → 抛 ``PayloadConflictError``，绝不覆盖既有复核单；
* 写回失败时先落 ``pending_writeback`` 占位行，重放成功后补齐回执，不新增行。

数据库路径可用构造参数指定；不指定时取 ``RXREC_BATCH_DB``，
再不指定则用系统临时目录，不指向项目内的样例或替身。
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from rxrec.engine.errors import RxrecError
from rxrec.export.reproducible import canonical_json
from rxrec.store.state import ReviewState

#: 默认数据库环境变量（与凭据无关，不进 MANAGED_ENV_VARS）
BATCH_DB_ENV = "RXREC_BATCH_DB"

#: 写回未成功时的台账状态
PENDING_WRITEBACK = "pending_writeback"


class PayloadConflictError(RxrecError):
    """同一幂等键携带了不同载荷：拒绝覆盖既有复核单。"""

    def __init__(self, idempotency_key: str, existing: str, incoming: str) -> None:
        super().__init__(
            f"幂等键 {idempotency_key} 已对应另一份载荷，拒绝覆盖既有复核单",
            hint="请核对批次与勾选项；同一 patient_ref|batch_ref 只能提交一份载荷",
        )
        self.idempotency_key = idempotency_key
        self.existing_fingerprint = existing
        self.incoming_fingerprint = incoming


def _escape_key_segment(value: str) -> str:
    """段内分隔符转义规则：仅把 ``|`` 换成 ``%7C``，其余字符原样保留。

    转义后每段都不再含 ``|``，拼接串里唯一的分隔符就是中间那一个，于是
    ``("A|B", "C")`` 与 ``("A", "B|C")`` 得到不同的键；不含竖线的普通值
    不发生转义，键仍严格等于文档约定的 ``sha256(patient_ref|batch_ref)``。
    """
    return value.replace("|", "%7C")


def idempotency_key(patient_ref: str, batch_ref: str) -> str:
    """``sha256(patient_ref|batch_ref)``：64 位小写十六进制（每段先转义分隔符）。"""
    if not patient_ref or not batch_ref:
        raise ValueError("幂等键需要非空的 patient_ref 与 batch_ref")
    patient_part = _escape_key_segment(patient_ref)
    batch_part = _escape_key_segment(batch_ref)
    raw = f"{patient_part}|{batch_part}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def payload_fingerprint(payload: Any) -> str:
    """载荷指纹：规范化 JSON（键排序 + 时间戳占位）的 SHA-256。"""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def make_receipt_no(key: str, fingerprint: str) -> str:
    """由幂等键与载荷指纹确定回执号：同键同载荷自然得到同一回执。"""
    digest = hashlib.sha256(f"{key}|{fingerprint}".encode("utf-8")).hexdigest()
    return f"R-{digest[:12].upper()}"


def _now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


@dataclass(frozen=True)
class BatchRecord:
    """台账一行。"""

    patient_ref: str
    batch_ref: str
    idempotency_key: str
    review_state: str
    receipt_no: str
    submitted_at: str
    operator: str
    payload_fingerprint: str

    def as_dict(self) -> dict[str, str]:
        return {
            "patient_ref": self.patient_ref,
            "batch_ref": self.batch_ref,
            "idempotency_key": self.idempotency_key,
            "review_state": self.review_state,
            "receipt_no": self.receipt_no,
            "submitted_at": self.submitted_at,
            "operator": self.operator,
            "payload_fingerprint": self.payload_fingerprint,
        }


def _resolve_db_path(db_path: str | Path | None) -> str:
    if db_path is not None:
        return str(db_path)
    env_path = os.environ.get(BATCH_DB_ENV, "").strip()
    if env_path:
        return env_path
    return str(Path(tempfile.gettempdir()) / "rxrec-batch-ledger.sqlite3")


class BatchLedger:
    """批次台账（SQLite，按幂等键唯一约束）。"""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = _resolve_db_path(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS batches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    patient_ref TEXT NOT NULL,
                    batch_ref TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    review_state TEXT NOT NULL,
                    receipt_no TEXT NOT NULL,
                    submitted_at TEXT NOT NULL,
                    operator TEXT NOT NULL,
                    payload_fingerprint TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_batches_patient ON batches(patient_ref);
                CREATE INDEX IF NOT EXISTS idx_batches_batch ON batches(batch_ref);
                CREATE INDEX IF NOT EXISTS idx_batches_receipt ON batches(receipt_no);
                """
            )
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _to_record(row: sqlite3.Row) -> BatchRecord:
        return BatchRecord(
            patient_ref=row["patient_ref"],
            batch_ref=row["batch_ref"],
            idempotency_key=row["idempotency_key"],
            review_state=row["review_state"],
            receipt_no=row["receipt_no"],
            submitted_at=row["submitted_at"],
            operator=row["operator"],
            payload_fingerprint=row["payload_fingerprint"],
        )

    def submit_once(
        self,
        *,
        patient_ref: str,
        batch_ref: str,
        payload: Mapping[str, Any] | Any,
        operator: str,
        review_state: str = ReviewState.SUBMITTED,
        receipt_no: str = "",
        submitted_at: str | None = None,
        write_pending: bool = False,
    ) -> BatchRecord:
        """按幂等键登记一次提交：同键同载荷幂等，同键异载荷拒绝。

        ``write_pending=True`` 用于写回失败先占位（状态 ``pending_writeback``、
        回执号留空）；后续用同键同载荷再次调用并带 ``receipt_no`` 只会补齐
        同一行，不会新增第二份复核单。
        """
        key = idempotency_key(patient_ref, batch_ref)
        fingerprint = payload_fingerprint(payload)
        stamp = submitted_at or _now_iso()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM batches WHERE idempotency_key = ?", (key,)
            ).fetchone()
            if existing is not None:
                if existing["payload_fingerprint"] != fingerprint:
                    raise PayloadConflictError(
                        key, existing["payload_fingerprint"], fingerprint
                    )
                # 同键同载荷：回执已存在则原样返回，行数不变；
                # 占位行尚未拿到回执时只补齐回执与状态，仍不新增行。
                if write_pending or (existing["receipt_no"] and not receipt_no):
                    conn.commit()
                    return self._to_record(existing)
                if existing["receipt_no"]:
                    conn.commit()
                    return self._to_record(existing)
                final_receipt = receipt_no or make_receipt_no(key, fingerprint)
                conn.execute(
                    "UPDATE batches SET review_state = ?, receipt_no = ?, submitted_at = ?, operator = ? "
                    "WHERE idempotency_key = ?",
                    (review_state, final_receipt, stamp, operator, key),
                )
                conn.commit()
                updated = conn.execute(
                    "SELECT * FROM batches WHERE idempotency_key = ?", (key,)
                ).fetchone()
                assert updated is not None
                return self._to_record(updated)

            new_receipt = "" if write_pending else (receipt_no or make_receipt_no(key, fingerprint))
            new_state = PENDING_WRITEBACK if write_pending else review_state
            conn.execute(
                "INSERT INTO batches "
                "(patient_ref, batch_ref, idempotency_key, review_state, receipt_no, "
                "submitted_at, operator, payload_fingerprint) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (patient_ref, batch_ref, key, new_state, new_receipt, stamp, operator, fingerprint),
            )
            conn.commit()
            return BatchRecord(
                patient_ref=patient_ref,
                batch_ref=batch_ref,
                idempotency_key=key,
                review_state=new_state,
                receipt_no=new_receipt,
                submitted_at=stamp,
                operator=operator,
                payload_fingerprint=fingerprint,
            )
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def mark_pending_writeback(
        self,
        *,
        patient_ref: str,
        batch_ref: str,
        payload: Mapping[str, Any] | Any,
        operator: str,
    ) -> BatchRecord:
        """写回失败先标 pending_writeback（占位但不产生第二份复核单）。"""
        return self.submit_once(
            patient_ref=patient_ref,
            batch_ref=batch_ref,
            payload=payload,
            operator=operator,
            write_pending=True,
        )

    def finalize(
        self,
        *,
        patient_ref: str,
        batch_ref: str,
        payload: Mapping[str, Any] | Any,
        receipt_no: str,
        operator: str,
    ) -> BatchRecord:
        """重放成功后补齐同键同载荷那行的回执号。"""
        return self.submit_once(
            patient_ref=patient_ref,
            batch_ref=batch_ref,
            payload=payload,
            operator=operator,
            receipt_no=receipt_no,
        )

    def by_batch(self, batch_ref: str) -> list[BatchRecord]:
        """按批次号反查（一个批次可对应多名患者）。"""
        return self._query("batch_ref", batch_ref)

    def by_patient(self, patient_ref: str) -> list[BatchRecord]:
        """按患者假名反查（一名患者可跨多个批次）。"""
        return self._query("patient_ref", patient_ref)

    def by_receipt(self, receipt_no: str) -> BatchRecord | None:
        """按回执号反查唯一一行；查不到返回 None。"""
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM batches WHERE receipt_no = ?", (receipt_no,)).fetchone()
            return self._to_record(row) if row is not None else None
        finally:
            conn.close()

    def _query(self, column: str, value: str) -> list[BatchRecord]:
        # column 为本模块内部固定的两个列名，不接受外部拼接。
        assert column in {"batch_ref", "patient_ref"}
        conn = self._connect()
        try:
            rows = conn.execute(
                f"SELECT * FROM batches WHERE {column} = ? ORDER BY id", (value,)
            ).fetchall()
            return [self._to_record(row) for row in rows]
        finally:
            conn.close()

    def count(self) -> int:
        """台账行数（幂等性断言用）。"""
        conn = self._connect()
        try:
            return int(conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0])
        finally:
            conn.close()


__all__ = [
    "BATCH_DB_ENV",
    "PENDING_WRITEBACK",
    "BatchLedger",
    "BatchRecord",
    "PayloadConflictError",
    "idempotency_key",
    "make_receipt_no",
    "payload_fingerprint",
]
