"""装配引擎与失败纪律。

本目录对应源产品主路径中的压缩流水线（内容分派 → 无损压密 → 冗余门限 →
留底 → 按需取回）。本轮先落错误层级与失败纪律，后续任务补齐各段。
"""

from rxrec.engine.errors import (
    ConfigError,
    EvidenceMismatchError,
    ParseError,
    RowConservationError,
    RxrecError,
    SourceUnavailableError,
)

__all__ = [
    "RxrecError",
    "ConfigError",
    "ParseError",
    "RowConservationError",
    "EvidenceMismatchError",
    "SourceUnavailableError",
]
