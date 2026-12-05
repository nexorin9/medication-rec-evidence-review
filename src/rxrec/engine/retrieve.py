"""按需取回：按 ``<<origin:HASH>>`` 标记把原文从留底库取回。

对应源产品主路径 `ccr/mod.rs` 的 retrieval 工具调用：结论只带标记，
原文在模型/药师真正要看时按标记取回。本模块的纪律：

* 标记**不存在 / 已过期 / 哈希不符**是三种明确错误，**绝不返回空内容冒充成功**；
* 每次取回写一行审计（谁、何时、取哪条标记），返回给调用方可查的 dict；
* 日志只记标记与 key（都是哈希），不记载荷。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from rxrec.store.origins import (
    OriginExpiredError,
    OriginIntegrityError,
    OriginNotFoundError,
    OriginReadError,
    OriginStore,
)

logger = logging.getLogger(__name__)


class RetrievalError(ValueError):
    """原文取回失败（含标记格式非法）。"""


class MarkerNotFoundError(RetrievalError):
    """标记不存在。"""


class MarkerExpiredError(RetrievalError):
    """标记已过期。"""


class MarkerHashMismatchError(RetrievalError):
    """载荷哈希与标记不符。"""


@dataclass(frozen=True)
class RetrievalResult:
    """一次成功取回的结果与审计记录。"""

    marker: str
    key: str
    source: str
    payload: str
    audit: dict[str, object]

    def as_dict(self) -> dict[str, object]:
        return {
            "marker": self.marker,
            "key": self.key,
            "source": self.source,
            "payload": self.payload,
            "audit": dict(self.audit),
        }


def _now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def retrieve(
    marker: str,
    origin_store: OriginStore,
    *,
    actor: str = "system",
) -> RetrievalResult:
    """按标记取回原文；三种失败路径各自显式报错。"""
    try:
        record = origin_store.lookup(marker)
    except OriginNotFoundError as exc:
        raise MarkerNotFoundError("取回失败：原文标记不存在") from exc
    except OriginExpiredError as exc:
        raise MarkerExpiredError("取回失败：原文标记已过期") from exc
    except OriginIntegrityError as exc:
        raise MarkerHashMismatchError("取回失败：原文载荷哈希不符") from exc
    except OriginReadError as exc:
        raise RetrievalError("取回失败：原文标记格式非法") from exc

    audit: dict[str, object] = {
        "marker": marker,
        "key": record.key,
        "source": record.source,
        "actor": actor,
        "retrieved_at": _now_iso(),
    }
    logger.info(
        "原文取回 key=%s actor=%s marker=%s",
        record.key,
        actor,
        marker,
    )
    return RetrievalResult(
        marker=marker,
        key=record.key,
        source=record.source,
        payload=record.payload,
        audit=audit,
    )


def retrieve_payload(marker: str, origin_store: OriginStore, *, actor: str = "system") -> str:
    """只要原文的便捷形式。"""
    return retrieve(marker, origin_store, actor=actor).payload


__all__ = [
    "RetrievalError",
    "MarkerNotFoundError",
    "MarkerExpiredError",
    "MarkerHashMismatchError",
    "RetrievalResult",
    "retrieve",
    "retrieve_payload",
]
