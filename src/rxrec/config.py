"""环境变量凭据位。

纪律与源产品一致（github_ref/headroom/headroom/proxy/runtime_env.py：一律走 getenv，
不落配置文件）：所有端点与凭据只从环境变量读，缺任一必需项明确报错并指出缺哪一个，
**不静默退回本地样例**。
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from rxrec.engine.errors import ConfigError

# 端点与凭据（读写两端的真实外发调用）
REGIONAL_RECORD_BASE_URL = "REGIONAL_RECORD_BASE_URL"
REGIONAL_RECORD_TOKEN = "REGIONAL_RECORD_TOKEN"
HIS_DB_DSN = "HIS_DB_DSN"
HIS_DB_USER = "HIS_DB_USER"
HIS_DB_PASSWORD = "HIS_DB_PASSWORD"
PHARMACY_BASE_URL = "PHARMACY_BASE_URL"
PHARMACY_TOKEN = "PHARMACY_TOKEN"
MODEL_BASE_URL = "MODEL_BASE_URL"
MODEL_API_KEY = "MODEL_API_KEY"
MODEL_NAME = "MODEL_NAME"
MODEL_TIMEOUT_SECONDS = "MODEL_TIMEOUT_SECONDS"
MODEL_MAX_RETRIES = "MODEL_MAX_RETRIES"

#: 12 个受管环境变量，供 `rxrec doctor` 逐项点名用
MANAGED_ENV_VARS: tuple[str, ...] = (
    REGIONAL_RECORD_BASE_URL,
    REGIONAL_RECORD_TOKEN,
    HIS_DB_DSN,
    HIS_DB_USER,
    HIS_DB_PASSWORD,
    PHARMACY_BASE_URL,
    PHARMACY_TOKEN,
    MODEL_BASE_URL,
    MODEL_API_KEY,
    MODEL_NAME,
    MODEL_TIMEOUT_SECONDS,
    MODEL_MAX_RETRIES,
)


@dataclass(frozen=True)
class EnvSettings:
    """一次运行内读取到的环境变量快照。"""

    values: dict[str, str]

    @classmethod
    def from_env(cls) -> "EnvSettings":
        return cls(values={name: os.environ[name] for name in MANAGED_ENV_VARS if name in os.environ})

    def get(self, name: str, default: str = "") -> str:
        return self.values.get(name, default)

    def missing(self, names: tuple[str, ...] | None = None) -> list[str]:
        """返回缺失的变量名（按 MANAGED_ENV_VARS 的固定顺序，便于逐项点名）。"""
        wanted = names if names is not None else MANAGED_ENV_VARS
        return [name for name in wanted if not self.values.get(name)]

    def require(self, name: str, *, hint: str = "") -> str:
        """取必需项；缺失即报错并点名是哪一个。"""
        value = self.values.get(name, "")
        if not value:
            raise ConfigError(name, hint=hint)
        return value

    def require_all(self, names: tuple[str, ...], *, hint: str = "") -> None:
        missing = self.missing(names)
        if missing:
            raise ConfigError(
                missing[0],
                hint=hint or f"本次运行需要 {len(missing)} 个环境变量，缺：{'、'.join(missing)}",
            )


__all__ = [
    "EnvSettings",
    "MANAGED_ENV_VARS",
    "REGIONAL_RECORD_BASE_URL",
    "REGIONAL_RECORD_TOKEN",
    "HIS_DB_DSN",
    "HIS_DB_USER",
    "HIS_DB_PASSWORD",
    "PHARMACY_BASE_URL",
    "PHARMACY_TOKEN",
    "MODEL_BASE_URL",
    "MODEL_API_KEY",
    "MODEL_NAME",
    "MODEL_TIMEOUT_SECONDS",
    "MODEL_MAX_RETRIES",
]
