"""原文留底库：SQLite WAL + 哈希标记 + 双 TTL 惰性清理。

对应源产品主路径 `ccr/mod.rs` 的 `SqliteCcrStore` 与 `marker_for`：
压密把字节从线上拿掉，但原文按哈希**留在库里**，检索标记可反解回原文。
本模块把那套机制改写到医院材料：

    marker_for(payload) -> "<<origin:HASH>>"
    resolve(marker)     -> key（一一对应、可反解）

TTL 纪律（对齐源产品的「idle window + absolute cap」）：

* ``idle_ttl_seconds`` 默认 24 小时——每次成功读取重置滑动窗口；
* ``absolute_ttl_seconds`` 默认 7 天——从写入起算的绝对上限，防止长期访问钉住条目；
* 读取时惰性清理过期条目，只写一行**不含载荷**的日志（条数而已）；
* 同一 payload 幂等，``INSERT OR IGNORE`` 不产生第二条；
* 写失败立即中止并显式报错，异常消息与载荷不进日志（只留异常类型）。
"""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

#: 环境变量：留底库路径（凭据不落配置文件，这里只放路径，不放任何凭据）
ENV_ORIGINS_DB = "RXREC_ORIGINS_DB"

#: 空闲窗口 24 小时；绝对上限 7 天（单位：秒）
IDLE_TTL_SECONDS = 24 * 60 * 60
ABSOLUTE_TTL_SECONDS = 7 * 24 * 60 * 60

MARKER_PREFIX = "<<origin:"
MARKER_SUFFIX = ">>"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS origins (
    key            TEXT PRIMARY KEY,
    source         TEXT NOT NULL,
    payload        TEXT NOT NULL,
    created_at     REAL NOT NULL,
    last_access_at REAL NOT NULL,
    expires_at     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS origins_expires_idx ON origins(expires_at);
"""


class OriginReadError(ValueError):
    """原文标记读失败（不存在 / 过期 / 哈希不符）。"""


class OriginNotFoundError(OriginReadError):
    """标记在留底库里不存在。"""


class OriginExpiredError(OriginReadError):
    """标记存在但已过期。"""


class OriginIntegrityError(OriginReadError):
    """载荷哈希与标记不符（留底被改动过）。"""


class OriginWriteError(RuntimeError):
    """留底写入失败：失败即中止，显式报错。"""


@dataclass(frozen=True)
class OriginRecord:
    """一条留底记录。"""

    key: str
    source: str
    payload: str
    created_at: float
    last_access_at: float
    expires_at: float

    def as_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "source": self.source,
            "payload": self.payload,
            "created_at": self.created_at,
            "last_access_at": self.last_access_at,
            "expires_at": self.expires_at,
        }


def compute_key(payload: str) -> str:
    """原文载荷的 SHA-256（64 位小写十六进制）。"""
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def marker_for(payload: str) -> str:
    """由载荷算出可反解的原文标记。"""
    return f"{MARKER_PREFIX}{compute_key(payload)}{MARKER_SUFFIX}"


def resolve(marker: str) -> str:
    """把标记反解为 key；格式非法显式报错，不返回空串。"""
    if (
        not isinstance(marker, str)
        or not marker.startswith(MARKER_PREFIX)
        or not marker.endswith(MARKER_SUFFIX)
    ):
        raise OriginReadError("原文标记格式非法")
    key = marker[len(MARKER_PREFIX) : -len(MARKER_SUFFIX)]
    if len(key) != 64 or any(char not in "0123456789abcdef" for char in key):
        raise OriginReadError("原文标记哈希非法")
    return key


def _default_db_path() -> Path:
    return Path(tempfile.gettempdir()) / "rxrec-origins" / "origins.sqlite3"


def _resolve_db_path(db_path: str | Path | None) -> Path:
    if db_path is not None:
        return Path(db_path)
    from_env = os.environ.get(ENV_ORIGINS_DB, "")
    return Path(from_env) if from_env else _default_db_path()


class OriginStore:
    """原文留底库（WAL 模式，可多进程共享同一库文件）。"""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        idle_ttl_seconds: float = IDLE_TTL_SECONDS,
        absolute_ttl_seconds: float = ABSOLUTE_TTL_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.db_path = _resolve_db_path(db_path)
        self.idle_ttl_seconds = float(idle_ttl_seconds)
        self.absolute_ttl_seconds = float(absolute_ttl_seconds)
        self._clock = clock
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as connection:
                connection.executescript(_SCHEMA)
        except sqlite3.Error as exc:
            logger.error("留底库初始化失败（异常类型 %s）", type(exc).__name__)
            raise OriginWriteError("原文留底库初始化失败，已中止") from None
        except OSError as exc:
            logger.error("留底库目录创建失败（异常类型 %s）", type(exc).__name__)
            raise OriginWriteError("原文留底库目录不可创建，已中止") from None

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.db_path), timeout=30)
        connection.execute("PRAGMA journal_mode=WAL")
        return connection

    def put(self, payload: str, source: str = "") -> str:
        """写入一份原文，返回 key；同 payload 幂等，不产生第二条。"""
        key = compute_key(payload)
        now = self._clock()
        expires_at = min(now + self.idle_ttl_seconds, now + self.absolute_ttl_seconds)
        try:
            with self._connect() as connection:
                connection.execute(
                    "INSERT OR IGNORE INTO origins"
                    "(key, source, payload, created_at, last_access_at, expires_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (key, source, payload, now, now, expires_at),
                )
        except sqlite3.Error as exc:
            logger.error("原文留底写入失败（异常类型 %s）", type(exc).__name__)
            raise OriginWriteError("原文留底写入失败，已中止") from None
        return key

    def _expiry_of(self, created_at: float, last_access_at: float) -> float:
        """滑动窗口与绝对窗口取更早者。"""
        return min(
            last_access_at + self.idle_ttl_seconds,
            created_at + self.absolute_ttl_seconds,
        )

    def lookup(self, marker: str) -> OriginRecord:
        """按标记取回原文；不存在 / 过期 / 哈希不符分别显式报错。"""
        key = resolve(marker)
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT key, source, payload, created_at, last_access_at, expires_at"
                    " FROM origins WHERE key = ?",
                    (key,),
                ).fetchone()
        except sqlite3.Error as exc:
            logger.error("原文留底读取失败（异常类型 %s）", type(exc).__name__)
            raise OriginWriteError("原文留底读取失败，已中止") from None
        if row is None:
            raise OriginNotFoundError("原文标记不存在，无法取回原文")

        _, source, payload, created_at, last_access_at, stored_expiry = row
        now = self._clock()
        expiry = min(stored_expiry, self._expiry_of(created_at, last_access_at))
        if now > expiry:
            self.purge_expired()
            raise OriginExpiredError("原文标记已过期，无法取回原文")
        if compute_key(payload) != key:
            raise OriginIntegrityError("原文载荷哈希与标记不符，拒绝返回")

        next_expiry = self._expiry_of(created_at, now)
        try:
            with self._connect() as connection:
                connection.execute(
                    "UPDATE origins SET last_access_at = ?, expires_at = ? WHERE key = ?",
                    (now, next_expiry, key),
                )
        except sqlite3.Error as exc:
            logger.error("原文留底访问时间更新失败（异常类型 %s）", type(exc).__name__)
            raise OriginWriteError("原文留底访问时间更新失败，已中止") from None
        self.purge_expired()
        return OriginRecord(
            key=key,
            source=source,
            payload=payload,
            created_at=created_at,
            last_access_at=now,
            expires_at=next_expiry,
        )

    def get(self, marker: str) -> str:
        """取回原文载荷（:meth:`lookup` 的便捷形式）。"""
        return self.lookup(marker).payload

    def purge_expired(self) -> int:
        """惰性清理过期条目，返回清理条数；只记条数，不记载荷。"""
        now = self._clock()
        try:
            with self._connect() as connection:
                cursor = connection.execute("DELETE FROM origins WHERE expires_at <= ?", (now,))
                deleted = cursor.rowcount
        except sqlite3.Error as exc:
            logger.error("原文留底清理失败（异常类型 %s）", type(exc).__name__)
            raise OriginWriteError("原文留底清理失败，已中止") from None
        if deleted:
            logger.info("原文留底惰性清理过期条目 %s 条", deleted)
        return deleted

    def count(self) -> int:
        """当前库内条目数（含尚未清理的过期条目，便于测试核对）。"""
        with self._connect() as connection:
            row = connection.execute("SELECT COUNT(*) FROM origins").fetchone()
        return int(row[0])

    def expires_at_for(self, key: str) -> float | None:
        """查某条目的到期时刻（测试与审计用）。"""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT expires_at FROM origins WHERE key = ?", (key,)
            ).fetchone()
        return None if row is None else float(row[0])


__all__ = [
    "ENV_ORIGINS_DB",
    "IDLE_TTL_SECONDS",
    "ABSOLUTE_TTL_SECONDS",
    "OriginReadError",
    "OriginNotFoundError",
    "OriginExpiredError",
    "OriginIntegrityError",
    "OriginWriteError",
    "OriginRecord",
    "compute_key",
    "marker_for",
    "resolve",
    "OriginStore",
]
