"""失败即中止、载荷不入日志的错误层级。

对应源产品主路径中「失败即中止流水线，异常消息与载荷一律不入日志，
只留栈帧与异常类型」的纪律（github_ref/headroom/headroom/transforms/pipeline.py:35-47）。

本模块只定义错误类型与「可对外展示的一句话」；最外层 CLI 把它们翻译成
一行可操作的 `Error:` 文案（见 src/rxrec/cli/main.py 的 RxrecGroup.invoke）。
"""

from __future__ import annotations


class RxrecError(Exception):
    """本产品所有可预期错误的基类。

    ``message`` 是面向使用者的一句话说明（可含文件名、行号、缺哪个环境变量）；
    内部异常消息与载荷不进日志（只留类型与栈帧）。
    """

    def __init__(self, message: str, *, hint: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint

    def __str__(self) -> str:  # pragma: no cover - 平凡实现
        return self.message


class ConfigError(RxrecError):
    """环境变量缺失或取值非法。"""

    def __init__(self, var_name: str, hint: str = "") -> None:
        super().__init__(
            f"缺少环境变量 {var_name}，请先配置后重跑",
            hint=hint or f"在 .env 或 shell 中导出 {var_name} 即可",
        )
        self.var_name = var_name


class ParseError(RxrecError):
    """输入材料解析失败：文件坏了、编码坏了、表头认不出、行数对不上。"""

    def __init__(self, message: str, *, source: str = "", line_no: int | None = None, hint: str = "") -> None:
        where = ""
        if source:
            where = f"（{source}"
            if line_no is not None:
                where += f" 第 {line_no} 行"
            where += "）"
        super().__init__(f"{message}{where}", hint=hint)
        self.source = source
        self.line_no = line_no


class RowConservationError(ParseError):
    """行数守恒失败：输入行数与解析行数对不上，说明有行被静默丢掉。

    丢行意味着药师少看了一条药，因此这不是警告而是错误。
    """


class EvidenceMismatchError(RxrecError):
    """证据定位失败：摘录不是原文行的子串。"""

    def __init__(self, message: str, *, source: str = "", line_no: int | None = None, hint: str = "") -> None:
        where = ""
        if source:
            where = f"（{source}"
            if line_no is not None:
                where += f" 第 {line_no} 行"
            where += "）"
        super().__init__(f"{message}{where}", hint=hint)
        self.source = source
        self.line_no = line_no


class SourceUnavailableError(RxrecError):
    """某一路取数不可用（连不上 / 认证失败 / 凭据缺失）。"""

    def __init__(self, message: str, *, source: str = "", hint: str = "") -> None:
        super().__init__(message if not source else f"{message}（来源 {source}）", hint=hint)
        self.source = source


class RedactionError(RxrecError):
    """脱敏自检未通过：导出包里出现了患者可识别信息。

    命中内容不回显（回显等于把患者信息抄进日志）——只报文件与行。
    """

    def __init__(self, message: str, *, hits: str = "", hint: str = "") -> None:
        super().__init__(message, hint=hint)
        self.hits = hits


__all__ = [
    "RxrecError",
    "ConfigError",
    "ParseError",
    "RowConservationError",
    "EvidenceMismatchError",
    "SourceUnavailableError",
    "RedactionError",
]
