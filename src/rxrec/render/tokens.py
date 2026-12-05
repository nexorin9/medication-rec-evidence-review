"""设计令牌加载与终端语义色。

令牌唯一真源是仓库根的 ``design-system/tokens.json``；终端渲染面
（``rxrec.render``）与表格渲染面（``rxrec.export.xlsx_style``）读**同一份**，
不许各写一套颜色——药师每天看的是同一张表，两边口径必须一致。

纪律与 ``uis/UI_BASELINE.md`` 一致：

* 令牌先行：颜色 / 字号 / 间距 / 时长一律取自令牌文件，源码里不写裸色值；
* 颜色不单独承载含义：状态必须同时带几何标记与文字标签；
* 禁 emoji 当图标：标记只用几何字符（● ○ ▲ ▼ ■ □ ▌）。

查找顺序（先到先得）：

1. 环境变量 ``RXREC_TOKENS_PATH`` 指定的路径；
2. 仓库源码树里的 ``design-system/tokens.json``（editable 安装 / 源码运行）；
3. 包内副本 ``rxrec/render/tokens.json``（非 editable 安装的兜底，由
   ``scripts/sync_tokens.py`` 同步，两份内容必须逐字节一致）。
"""

from __future__ import annotations

import json
import os
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

from rxrec.engine.errors import ConfigError

#: 令牌文件名
TOKEN_FILE_NAME = "tokens.json"

#: 相对仓库根的规范位置
CANONICAL_RELATIVE = ("design-system", TOKEN_FILE_NAME)

#: 包内副本（非 editable 安装兜底）
PACKAGED_COPY = Path(__file__).with_name(TOKEN_FILE_NAME)

#: 允许覆盖令牌路径的环境变量
TOKEN_PATH_ENV = "RXREC_TOKENS_PATH"

#: 语义色档位（终端与 XLSX 共用同一批名字）
SEMANTIC_NAMES: tuple[str, ...] = ("normal", "hit", "undecidable", "unavailable", "error")

#: 七态占位（默认 / 禁用 / 加载 / 空 / 错 / 焦点 / 悬停说明）
STATE_NAMES: tuple[str, ...] = (
    "default",
    "disabled",
    "loading",
    "empty",
    "error",
    "focus",
    "hover",
)

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _candidate_paths() -> list[Path]:
    """按优先级列出令牌文件的候选位置。"""
    candidates: list[Path] = []
    override = os.environ.get(TOKEN_PATH_ENV, "").strip()
    if override:
        candidates.append(Path(override).expanduser())
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidates.append(parent.joinpath(*CANONICAL_RELATIVE))
    candidates.append(PACKAGED_COPY)
    return candidates


def token_path() -> Path:
    """定位令牌文件；找不到就报错并说清去哪找。"""
    tried: list[str] = []
    for candidate in _candidate_paths():
        if candidate.is_file():
            return candidate
        tried.append(str(candidate))
    raise ConfigError(
        TOKEN_PATH_ENV,
        hint="找不到设计令牌文件 design-system/tokens.json；试过：" + "；".join(tried[:4]),
    )


@lru_cache(maxsize=1)
def load_tokens() -> dict[str, Any]:
    """读入并缓存令牌表。"""
    path = token_path()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(
            TOKEN_PATH_ENV,
            hint=f"令牌文件读不出来：{path}（{type(exc).__name__}）",
        ) from exc
    if not isinstance(payload, dict):
        raise ConfigError(TOKEN_PATH_ENV, hint=f"令牌文件格式不对，应为 JSON 对象：{path}")
    return payload


def token_section(*keys: str) -> dict[str, Any]:
    """按路径取一段令牌（例如 ``token_section("terminal", "semantic")``）。"""
    node: Any = load_tokens()
    for key in keys:
        if not isinstance(node, dict) or key not in node:
            raise ConfigError(
                TOKEN_PATH_ENV,
                hint=f"令牌表缺键 {'.'.join(keys)}（文件：{token_path()}）",
            )
        node = node[key]
    if not isinstance(node, dict):
        raise ConfigError(TOKEN_PATH_ENV, hint=f"令牌 {'.'.join(keys)} 不是一段令牌")
    return node


def semantic_token(name: str) -> dict[str, Any]:
    """取一个语义色档位（正常 / 命中 / 判不出 / 不可用 / 错误）。"""
    section = token_section("terminal", "semantic")
    if name not in section:
        raise ConfigError(TOKEN_PATH_ENV, hint=f"终端语义色里没有 {name} 这一档")
    return dict(section[name])


def state_token(name: str) -> dict[str, Any]:
    """取一个渲染态占位（默认 / 禁用 / 加载 / 空 / 错 / 焦点 / 悬停说明）。"""
    section = token_section("terminal", "state")
    if name not in section:
        raise ConfigError(TOKEN_PATH_ENV, hint=f"渲染态里没有 {name} 这一态")
    return dict(section[name])


def marker(name: str) -> str:
    """取状态标记（几何字符；禁 emoji）。"""
    section = token_section("marker")
    if name not in section:
        raise ConfigError(TOKEN_PATH_ENV, hint=f"标记表里没有 {name} 这个标记")
    value = section[name]
    if not isinstance(value, str):
        raise ConfigError(TOKEN_PATH_ENV, hint=f"标记 {name} 不是字符串")
    return value


def xlsx_tokens() -> dict[str, Any]:
    """取 XLSX 样式令牌（三档底色 / 表头 / 列宽 / 冻结首行）。"""
    return token_section("xlsx")


def ansi_enabled(stream: Any = None) -> bool:
    """终端是否输出 ANSI 色。

    非 TTY（重定向到文件、CI、非交互 shell）一律关色，
    避免导出包里出现乱码；``NO_COLOR`` 环境变量同样关色。
    """
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("RXREC_FORCE_COLOR"):
        return True
    target = stream if stream is not None else sys.stdout
    isatty = getattr(target, "isatty", None)
    try:
        return bool(isatty and isatty())
    except Exception:  # pragma: no cover - 防御式
        return False


def colorize(text: str, semantic: str, *, enabled: bool | None = None) -> str:
    """按语义色给一段文字上色。

    上色后仍带文字内容——颜色只是辅助，标记与标签才是状态本身。
    """
    token = semantic_token(semantic)
    ansi = str(token.get("ansi", "")).strip()
    if not ansi:
        return text
    use = ansi_enabled() if enabled is None else enabled
    if not use:
        return text
    return f"\x1b[{ansi}m{text}\x1b[0m"


def colorize_state(text: str, state: str, *, enabled: bool | None = None) -> str:
    """按渲染态上色（七态占位用，不是语义色）。

    语义色（命中 / 判不出 / …）表达「这条判定是什么」，
    渲染态色（加载 / 空 / 错 / 焦点 / 悬停说明）表达「这块界面现在是什么状态」，
    两套不混用——药师扫一眼表头就知道该看颜色还是该看状态。
    """
    token = state_token(state)
    ansi = str(token.get("ansi", "")).strip()
    if not ansi:
        return text
    use = ansi_enabled() if enabled is None else enabled
    if not use:
        return text
    return f"\x1b[{ansi}m{text}\x1b[0m"


def strip_ansi(text: str) -> str:
    """去掉 ANSI 序列（写文件、比对文本时用）。"""
    return _ANSI_RE.sub("", text)


def style_with_marker(text: str, semantic: str, *, enabled: bool | None = None) -> str:
    """状态前缀 = 几何标记 + 文字，再上语义色。"""
    token = semantic_token(semantic)
    glyph = str(token.get("marker", "")).strip()
    label = str(token.get("label", "")).strip()
    prefix = " ".join(part for part in (glyph, label) if part)
    body = f"{prefix} {text}" if prefix else text
    return colorize(body, semantic, enabled=enabled)


__all__ = [
    "CANONICAL_RELATIVE",
    "PACKAGED_COPY",
    "SEMANTIC_NAMES",
    "STATE_NAMES",
    "TOKEN_FILE_NAME",
    "TOKEN_PATH_ENV",
    "ansi_enabled",
    "colorize",
    "colorize_state",
    "load_tokens",
    "marker",
    "semantic_token",
    "state_token",
    "strip_ansi",
    "style_with_marker",
    "token_path",
    "token_section",
    "xlsx_tokens",
]
