"""退避重试队列：写回失败先落 pending_writeback，成功重放后清队列。

队列是本地 SQLite，字段含载荷、重试次数、下次重试时刻、末次错误与状态。
指数退避基数 2 秒、最多 5 次（可用构造参数或环境变量覆盖）；连续失败到上限
标 ``poison`` 隔离，不再自动重放，等人介入。

重放与幂等键联动：同一 patient_ref|batch_ref 与同一载荷指纹只补回执、不新增
复核单。导出摘要通过 ``pending_count()`` 提示「N条待写回」。
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping

from rxrec.config import EnvSettings
from rxrec.store.batches import BatchLedger, idempotency_key, payload_fingerprint
from rxrec.writeback.pharmacy import WritebackResult, submit_review

#: 队列配置（非凭据，不进 MANAGED_ENV_VARS）
RETRY_DB_ENV = "RXREC_RETRY_DB"
RETRY_BASE_ENV = "RXREC_RETRY_BASE_SECONDS"
RETRY_MAX_ENV = "RXREC_RETRY_MAX_ATTEMPTS"

#: 默认指数退避基数（秒）与最大重试次数
DEFAULT_BASE_SECONDS = 2
DEFAULT_MAX_ATTEMPTS = 5

#: 队列项状态
STATUS_DUE = "due"
STATUS_INFLIGHT = "inflight"
STATUS_POISON = "poison"


@dataclass(frozen=True)
class RetryItem:
    """一条待重放载荷。"""

    id: int
    patient_ref: str
    batch_ref: str
    idempotency_key: str
    payload_fingerprint: str
    payload: dict[str, Any]
    retry_count: int
    next_retry_at: str
    last_error: str
    status: str


def _now() -> datetime:
    return datetime.now().replace(microsecond=0)


def _iso(moment: datetime) -> str:
    return moment.replace(microsecond=0).isoformat()


def _resolve_db_path(db_path: str | Path | None) -> str:
    if db_path is not None:
        return str(db_path)
    env_path = os.environ.get(RETRY_DB_ENV, "").strip()
    if env_path:
        return env_path
    return str(Path(tempfile.gettempdir()) / "rxrec-retry-queue.sqlite3")


def _config_int(env_name: str, default: int) -> int:
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def writeback_pending_summary(count: int) -> str:
    """导出摘要里的一句提示。"""
    return f"{count}条待写回"


class RetryQueue:
    """写回重试队列（SQLite）。"""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        base_seconds: float | None = None,
        max_attempts: int | None = None,
    ) -> None:
        self.db_path = _resolve_db_path(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.base_seconds = (
            float(base_seconds)
            if base_seconds is not None
            else float(_config_int(RETRY_BASE_ENV, DEFAULT_BASE_SECONDS))
        )
        self.max_attempts = (
            int(max_attempts)
            if max_attempts is not None
            else _config_int(RETRY_MAX_ENV, DEFAULT_MAX_ATTEMPTS)
        )
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS retry_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    patient_ref TEXT NOT NULL,
                    batch_ref TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    payload_fingerprint TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    next_retry_at TEXT NOT NULL,
                    last_error TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_retry_due ON retry_queue(status, next_retry_at);
                CREATE INDEX IF NOT EXISTS idx_retry_key ON retry_queue(idempotency_key, payload_fingerprint);
                """
            )
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _to_item(row: sqlite3.Row) -> RetryItem:
        return RetryItem(
            id=int(row["id"]),
            patient_ref=row["patient_ref"],
            batch_ref=row["batch_ref"],
            idempotency_key=row["idempotency_key"],
            payload_fingerprint=row["payload_fingerprint"],
            payload=json.loads(row["payload"]),
            retry_count=int(row["retry_count"]),
            next_retry_at=row["next_retry_at"],
            last_error=row["last_error"],
            status=row["status"],
        )

    def enqueue(
        self,
        payload: Mapping[str, Any],
        *,
        patient_ref: str = "",
        batch_ref: str = "",
        last_error: str = "",
    ) -> int:
        """入队一条写回载荷；同键同载荷不重复入队，返回队列行 id。"""
        patient_ref = patient_ref or str(payload.get("patient_ref") or "")
        batch_ref = batch_ref or str(payload.get("batch_ref") or "")
        if not patient_ref or not batch_ref:
            raise ValueError("重试载荷必须含 patient_ref 与 batch_ref")
        key = idempotency_key(patient_ref, batch_ref)
        fingerprint = payload_fingerprint(payload)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT id FROM retry_queue WHERE idempotency_key = ? AND payload_fingerprint = ? "
                "AND status IN (?, ?) ORDER BY id LIMIT 1",
                (key, fingerprint, STATUS_DUE, STATUS_INFLIGHT),
            ).fetchone()
            if existing is not None:
                conn.commit()
                return int(existing["id"])
            cursor = conn.execute(
                "INSERT INTO retry_queue "
                "(patient_ref, batch_ref, idempotency_key, payload_fingerprint, payload, "
                "retry_count, next_retry_at, last_error, status) "
                "VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)",
                (
                    patient_ref,
                    batch_ref,
                    key,
                    fingerprint,
                    json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    _iso(_now()),
                    last_error,
                    STATUS_DUE,
                ),
            )
            conn.commit()
            return int(cursor.lastrowid)
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def dequeue_due(
        self,
        *,
        now: str | None = None,
        limit: int | None = None,
        force: bool = False,
    ) -> list[RetryItem]:
        """取出到期条目并标 inflight；``force`` 用于人工 resume 立即重放。"""
        stamp = now or _iso(_now())
        sql = "SELECT * FROM retry_queue WHERE status = ?"
        params: list[Any] = [STATUS_DUE]
        if not force:
            sql += " AND next_retry_at <= ?"
            params.append(stamp)
        sql += " ORDER BY id"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(sql, params).fetchall()
            items: list[RetryItem] = []
            if rows:
                placeholders = ",".join("?" for _ in rows)
                ids = [int(row["id"]) for row in rows]
                conn.execute(
                    f"UPDATE retry_queue SET status = ? WHERE id IN ({placeholders})",
                    [STATUS_INFLIGHT, *ids],
                )
                # 重读已更新的行：返回的 item.status 应反映「出队即 inflight」。
                updated = conn.execute(
                    f"SELECT * FROM retry_queue WHERE id IN ({placeholders}) ORDER BY id", ids
                ).fetchall()
                items = [self._to_item(row) for row in updated]
            conn.commit()
            return items
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def get(self, item_id: int) -> RetryItem | None:
        """按 id 取一条队列项（含毒丸），供核查与人工介入。"""
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM retry_queue WHERE id = ?", (int(item_id),)).fetchone()
            return self._to_item(row) if row is not None else None
        finally:
            conn.close()

    def mark_success(self, item_id: int) -> None:
        """重放成功：清队列（物理删除，不留第二条复核单）。"""
        conn = self._connect()
        try:
            conn.execute("DELETE FROM retry_queue WHERE id = ?", (int(item_id),))
            conn.commit()
        finally:
            conn.close()

    def mark_failure(self, item_id: int, error: str) -> None:
        """失败一次：重试次数 +1，按 2 的幂退避；到上限标 poison。"""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT retry_count FROM retry_queue WHERE id = ?", (int(item_id),)
            ).fetchone()
            if row is None:
                conn.rollback()
                return
            count = int(row["retry_count"]) + 1
            if count >= self.max_attempts:
                conn.execute(
                    "UPDATE retry_queue SET retry_count = ?, last_error = ?, status = ?, "
                    "next_retry_at = ? WHERE id = ?",
                    (count, error, STATUS_POISON, _iso(_now()), int(item_id)),
                )
            else:
                delay = self.base_seconds * (2 ** (count - 1))
                conn.execute(
                    "UPDATE retry_queue SET retry_count = ?, last_error = ?, status = ?, "
                    "next_retry_at = ? WHERE id = ?",
                    (count, error, STATUS_DUE, _iso(_now() + timedelta(seconds=delay)), int(item_id)),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def mark_poison(self, item_id: int, error: str = "") -> None:
        """毒丸隔离：连续失败到上限或业务错误不再自动重放。"""
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE retry_queue SET status = ?, last_error = ?, next_retry_at = ? WHERE id = ?",
                (STATUS_POISON, error, _iso(_now()), int(item_id)),
            )
            conn.commit()
        finally:
            conn.close()

    def pending_count(self, *, include_poison: bool = False) -> int:
        """待写回条数（导出摘要用）。"""
        statuses = [STATUS_DUE, STATUS_INFLIGHT]
        if include_poison:
            statuses.append(STATUS_POISON)
        placeholders = ",".join("?" for _ in statuses)
        conn = self._connect()
        try:
            row = conn.execute(
                f"SELECT COUNT(*) FROM retry_queue WHERE status IN ({placeholders})", statuses
            ).fetchone()
            return int(row[0])
        finally:
            conn.close()

    def pending_summary(self) -> str:
        """导出摘要提示：N条待写回。"""
        return writeback_pending_summary(self.pending_count())

    def resume(
        self,
        *,
        ledger: BatchLedger | None = None,
        env: EnvSettings | None = None,
        operator: str = "",
        submit_fn: Callable[[RetryItem], WritebackResult] | None = None,
        force: bool = False,
    ) -> list[WritebackResult]:
        """重放到期条目；成功后清队列，失败按退避/毒丸规则处理。

        ``submit_fn`` 供测试注入替身；产品路径用写回客户端真实外发。
        与台账联动：同键同载荷只补回执，不产生第二份复核单。
        """
        results: list[WritebackResult] = []
        for item in self.dequeue_due(force=force):
            if submit_fn is not None:
                result = submit_fn(item)
            else:
                result = submit_review(
                    item.payload.get("findings", []),
                    item.patient_ref,
                    item.batch_ref,
                    env=env,
                    ledger=ledger,
                    operator=operator,
                )
            if result.ok:
                if ledger is not None and result.receipt_no:
                    ledger.finalize(
                        patient_ref=item.patient_ref,
                        batch_ref=item.batch_ref,
                        payload=item.payload,
                        receipt_no=result.receipt_no,
                        operator=operator,
                    )
                self.mark_success(item.id)
            elif result.needs_retry:
                self.mark_failure(item.id, result.message or result.error_code or "写回失败")
            else:
                self.mark_poison(item.id, result.error_code or result.message or "业务错误不重试")
            results.append(result)
        return results


__all__ = [
    "DEFAULT_BASE_SECONDS",
    "DEFAULT_MAX_ATTEMPTS",
    "RETRY_BASE_ENV",
    "RETRY_DB_ENV",
    "RETRY_MAX_ENV",
    "STATUS_DUE",
    "STATUS_INFLIGHT",
    "STATUS_POISON",
    "RetryItem",
    "RetryQueue",
    "writeback_pending_summary",
]
