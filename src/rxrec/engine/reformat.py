"""无损压密：五类医院材料各自去掉噪声，字段与值一项不丢。

对应源产品主路径的 `pipeline/mod.rs`：``ReformatTransform`` 把内容排得更密，
但输出与输入**语义等价**（JsonMinifier 只去空白）。本模块把这一机制改写为
医院材料的五种压密：

    * 外院处方行 —— 去空白与列对齐噪声
    * 本院医嘱行 —— 去重复头尾行
    * 检验 JSON —— 键值紧凑化
    * 过敏史 —— 合并重复段
    * 病历散文 —— 去样板段

**无损的三道机器断言**（:func:`assert_lossless`）：

1. 字段集相等（``before_fields == after_fields``）；
2. 值层面药名 / 剂量值 / 单位 / 频次 / 疗程 / 行号锚点逐项相等；
3. JSON 解析前后等价。

去行采用「置空保留行位」而非物理删行，确保行号锚点不漂移——证据链靠行号回指，
删一行就会让后面所有结论指错原文。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from rxrec.engine.errors import ParseError, RowConservationError
from rxrec.engine.router import (
    ROUTE_ALLERGY,
    ROUTE_EXTERNAL_RX,
    ROUTE_LAB_JSON,
    ROUTE_LOCAL_ORDER,
    ROUTE_NARRATIVE,
    RouteDecision,
)

# ---------------- 结果结构 ----------------


@dataclass
class ReformatResult:
    """一次压密的结果与守恒证据。"""

    compressed: str
    before_fields: set[str]
    after_fields: set[str]
    removed_noise: list[str] = field(default_factory=list)

    @property
    def conserved(self) -> bool:
        return self.before_fields == self.after_fields

    def as_dict(self) -> dict[str, object]:
        return {
            "compressed": self.compressed,
            "before_fields": sorted(self.before_fields),
            "after_fields": sorted(self.after_fields),
            "removed_noise": list(self.removed_noise),
        }


# ---------------- 通用小工具（不引入正则，按字符处理） ----------------

_DELIMITERS = ",;|\t"
_SPACES = " \t\u3000"
_VALUE_FIELD_WORDS = (
    "药品",
    "剂量",
    "单位",
    "频次",
    "疗程",
    "天数",
    "行号",
    "drug",
    "dose",
    "unit",
    "freq",
    "day",
)
#: 病历样板段起始词（整行命中即视为样板，压密时置空保留行位）
_NARRATIVE_BOILERPLATE = (
    "（本段为病历模板内容）",
    "以下无正文",
    "（系统自动生成）",
    "医师签名栏",
    "模板占位",
)
_FOOTER_EXACT = frozenset({"合计", "总计", "小计", "本页合计", "——", "---"})


def _collapse_spaces(text: str) -> str:
    """把空白与列对齐填充折叠为单个制表符，去掉首尾空白。"""
    out: list[str] = []
    previous_was_space = False
    for char in text:
        if char in _SPACES:
            if not previous_was_space:
                out.append("\t")
            previous_was_space = True
        else:
            out.append(char)
            previous_was_space = False
    return "".join(out).strip("\t")


def _split_cells(text: str) -> list[str]:
    """按制表符 / 逗号 / 分号 / 竖线切分一行，丢掉空列。"""
    collapsed = _collapse_spaces(text)
    cells: list[str] = []
    buffer: list[str] = []
    for char in collapsed:
        if char in _DELIMITERS:
            if buffer:
                cells.append("".join(buffer))
                buffer = []
        else:
            buffer.append(char)
    if buffer:
        cells.append("".join(buffer))
    return cells


def _is_value_field(name: str) -> bool:
    lowered = name.casefold()
    return any(word in lowered for word in _VALUE_FIELD_WORDS)


def _is_footer(cell: str) -> bool:
    """页尾/合计行判定（只用于结构化行）。"""
    text = cell.strip()
    if text in _FOOTER_EXACT:
        return True
    return text.startswith("第") and "页" in text and len(text) <= 12


def _is_boilerplate(line: str) -> bool:
    text = line.strip()
    return any(text.startswith(marker) for marker in _NARRATIVE_BOILERPLATE)


def _label_value(line: str) -> tuple[str, str] | None:
    """解析「标签：值」或「标签:值」；标签过长视为普通散文。"""
    for separator in ("：", ":"):
        if separator in line:
            key, value = line.split(separator, 1)
            key, value = key.strip(), value.strip()
            if 0 < len(key) <= 12:
                return key, value
            return None
    return None


def _identity_of(line: str) -> str:
    """散文段的去重身份：有标签用标签+值，否则用整行文本。"""
    parsed = _label_value(line)
    if parsed is not None:
        return f"{parsed[0]}={parsed[1]}"
    return _collapse_spaces(line)


# ---------------- 行式材料：字段与锚点 ----------------


def _row_fields(content: str) -> set[str]:
    for line in content.splitlines():
        if line.strip():
            return set(_split_cells(line))
    return set()


def _row_anchors(content: str) -> tuple[object, ...]:
    """逐行的 (行号, 字段名, 值) 锚点；重复表头与页尾行不计入。"""
    lines = content.splitlines()
    nonempty = [(number, line) for number, line in enumerate(lines, 1) if line.strip()]
    if not nonempty:
        return ()
    headers = _split_cells(nonempty[0][1])
    header_signature = tuple(headers)
    value_columns = [index for index, name in enumerate(headers) if _is_value_field(name)]
    anchors: list[object] = []
    for line_number, line in nonempty[1:]:
        cells = _split_cells(line)
        if tuple(cells) == header_signature:
            continue
        if cells and _is_footer(cells[0]):
            continue
        row: list[object] = []
        for index in value_columns:
            if index < len(cells):
                row.append((line_number, headers[index], cells[index]))
        anchors.append(tuple(row))
    return tuple(anchors)


# ---------------- 散文材料：字段与锚点（共享一套身份口径） ----------------


def _prose_signature(content: str) -> tuple[set[str], tuple[object, ...]]:
    """散文的字段集与锚点：样板段不算字段，重复段只记首次出现。"""
    fields: set[str] = set()
    anchors: list[object] = []
    seen: set[str] = set()
    for line_number, line in enumerate(content.splitlines(), 1):
        if not line.strip() or _is_boilerplate(line):
            continue
        identity = _identity_of(line)
        if identity in seen:
            continue
        seen.add(identity)
        parsed = _label_value(line)
        if parsed is not None:
            fields.add(parsed[0])
            anchors.append((line_number, parsed[0], parsed[1]))
        else:
            anchors.append((line_number, "", identity))
    return fields, tuple(anchors)


# ---------------- JSON 材料 ----------------


def _json_object(content: str) -> object:
    try:
        return json.loads(content)
    except (ValueError, TypeError) as exc:
        raise ParseError("检验 JSON 解析失败") from exc


def _json_fields(value: object) -> set[str]:
    fields: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                fields.add(str(key))
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(value)
    return fields


# ---------------- 守恒断言 ----------------


def assert_lossless(before: str, result: ReformatResult, route: str) -> None:
    """压密前后字段集与关键值逐项相等；JSON 解析等价。否则立即中止。"""
    if result.before_fields != result.after_fields:
        raise RowConservationError("压密前后字段集不一致")
    if route == ROUTE_LAB_JSON:
        if _json_object(before) != _json_object(result.compressed):
            raise RowConservationError("压密前后 JSON 解析结果不一致")
        return
    if route in (ROUTE_EXTERNAL_RX, ROUTE_LOCAL_ORDER):
        if _row_anchors(before) != _row_anchors(result.compressed):
            raise RowConservationError("压密前后用药字段值或行号锚点不一致")
        return
    if route in (ROUTE_ALLERGY, ROUTE_NARRATIVE):
        if _prose_signature(before) != _prose_signature(result.compressed):
            raise RowConservationError("压密前后散文条目值或行号锚点不一致")
        return
    # 未知形态不做压密，调用方不应走到这里
    raise RowConservationError("未知形态无法做守恒断言")


def _finish(before: str, lines: list[str], route: str, noise: list[str]) -> ReformatResult:
    """组装结果并立即跑守恒断言。"""
    compressed = "\n".join(lines)
    before_fields = (
        _json_fields(_json_object(before)) if route == ROUTE_LAB_JSON else _fields_of(before, route)
    )
    after_fields = (
        _json_fields(_json_object(compressed))
        if route == ROUTE_LAB_JSON
        else _fields_of(compressed, route)
    )
    result = ReformatResult(
        compressed=compressed,
        before_fields=before_fields,
        after_fields=after_fields,
        removed_noise=noise,
    )
    assert_lossless(before, result, route)
    return result


def _fields_of(content: str, route: str) -> set[str]:
    if route in (ROUTE_EXTERNAL_RX, ROUTE_LOCAL_ORDER):
        return _row_fields(content)
    if route in (ROUTE_ALLERGY, ROUTE_NARRATIVE):
        return _prose_signature(content)[0]
    return set()


# ---------------- 五种压密实现 ----------------


def reformat_external_rx(content: str) -> ReformatResult:
    """外院处方行：去空白与列对齐噪声，保留每行行号。"""
    lines: list[str] = []
    noise: list[str] = []
    noisy_rows = 0
    for number, line in enumerate(content.splitlines(), 1):
        if not line.strip():
            lines.append("")
            continue
        collapsed = _collapse_spaces(line)
        if collapsed != line.strip():
            noisy_rows += 1
        lines.append(collapsed)
    if noisy_rows:
        noise.append(f"列对齐空白（{noisy_rows} 行）")
    return _finish(content, lines, ROUTE_EXTERNAL_RX, noise)


def reformat_local_order(content: str) -> ReformatResult:
    """本院医嘱行：重复表头与页尾行置空保留行位，行号锚点不漂移。"""
    lines = content.splitlines()
    if not lines:
        return _finish(content, lines, ROUTE_LOCAL_ORDER, [])
    header = tuple(_split_cells(lines[0]))
    noise: list[str] = []
    for index in range(1, len(lines)):
        line = lines[index]
        if not line.strip():
            continue
        cells = _split_cells(line)
        if header and tuple(cells) == header:
            noise.append(f"重复表头行（第 {index + 1} 行）")
            lines[index] = ""
        elif cells and _is_footer(cells[0]):
            noise.append(f"页尾合计行（第 {index + 1} 行）")
            lines[index] = ""
    return _finish(content, lines, ROUTE_LOCAL_ORDER, noise)


def reformat_lab_json(content: str) -> ReformatResult:
    """检验 JSON：键值紧凑化，解析结果完全等价。"""
    value = _json_object(content)
    compressed = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    noise = ["JSON 缩进与换行空白"] if compressed != content else []
    return _finish(content, compressed.splitlines() or [""], ROUTE_LAB_JSON, noise)


def reformat_allergy(content: str) -> ReformatResult:
    """过敏史：合并重复段，重复行置空保留行位。"""
    lines = content.splitlines()
    seen: set[str] = set()
    noise: list[str] = []
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        identity = _identity_of(line)
        if identity in seen:
            noise.append(f"重复过敏史段（第 {index + 1} 行）")
            lines[index] = ""
        else:
            seen.add(identity)
    return _finish(content, lines, ROUTE_ALLERGY, noise)


def reformat_narrative(content: str) -> ReformatResult:
    """病历散文：样板段置空保留行位。"""
    lines = content.splitlines()
    noise: list[str] = []
    for index, line in enumerate(lines):
        if _is_boilerplate(line):
            noise.append(f"样板段（第 {index + 1} 行）")
            lines[index] = ""
    return _finish(content, lines, ROUTE_NARRATIVE, noise)


REFORMATTERS = {
    ROUTE_EXTERNAL_RX: reformat_external_rx,
    ROUTE_LOCAL_ORDER: reformat_local_order,
    ROUTE_LAB_JSON: reformat_lab_json,
    ROUTE_ALLERGY: reformat_allergy,
    ROUTE_NARRATIVE: reformat_narrative,
}


def reformat(content: str, route: str | RouteDecision) -> ReformatResult:
    """按形态分派压密器；unknown 形态不压密，显式报错，不静默吞。"""
    route_name = route.route if isinstance(route, RouteDecision) else route
    try:
        formatter = REFORMATTERS[route_name]
    except KeyError as exc:
        raise ParseError(f"形态 {route_name} 没有对应的压密支线") from exc
    return formatter(content)


__all__ = [
    "ReformatResult",
    "assert_lossless",
    "reformat_external_rx",
    "reformat_local_order",
    "reformat_lab_json",
    "reformat_allergy",
    "reformat_narrative",
    "reformat",
]
