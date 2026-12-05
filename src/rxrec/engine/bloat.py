"""五类域冗余估测器：纯函数、可复现、样本不足返回 None。

对应源产品主路径 `offloads/mod.rs` 与 `orchestrator.rs`：每条 offload 支线
自带一个**便宜的结构性** ``estimate_bloat``，编排器把它当作「是否值得留底」
的门控信号。本模块把那一层改写成医院材料的五类冗余：

    处方行重复率 / 检验 JSON 键值冗余 / 过敏史条目密度 /
    病历散文 n-gram 重复率 / 空行无效行占比

纪律：

* **纯函数**——只读输入字符串，不碰文件、不碰时钟、不读环境变量；
* **样本不足返回 ``(None, sample_size)``，不是低分**——低分意味着「确定不冗余」，
  而样本不足意味着「判不了」，两者不能混为一谈；
* 每个估测器 O(n) 扫描，无额外重活，便于编排器并行调用；
* 比值统一保留六位小数，同输入两次结果逐位相等。
"""

from __future__ import annotations

import json
from collections.abc import Callable

#: 行式 / 条目式估测器的最小样本量（低于此值判不了）
MIN_SAMPLE_SIZE = 5
#: n-gram 估测器的最小样本量
MIN_NGRAM_SAMPLE_SIZE = 8

EstimatorResult = tuple[float | None, int]


def _ratio(repeated: int, total: int) -> float:
    return round(1.0 - repeated / total, 6)


def _split_row(line: str) -> list[str]:
    """按制表符 / 逗号 / 分号 / 竖线切一行。"""
    cells: list[str] = []
    buffer: list[str] = []
    for char in line:
        if char in "\t,;|":
            if buffer:
                cells.append("".join(buffer).strip())
                buffer = []
        else:
            buffer.append(char)
    if buffer:
        cells.append("".join(buffer).strip())
    return [cell for cell in cells if cell]


def _is_footer(cell: str) -> bool:
    text = cell.strip()
    if text in {"合计", "总计", "小计", "本页合计", "——", "---"}:
        return True
    return text.startswith("第") and "页" in text and len(text) <= 12


def _label_value(line: str) -> tuple[str, str] | None:
    for separator in ("：", ":"):
        if separator in line:
            key, value = line.split(separator, 1)
            key, value = key.strip(), value.strip()
            if 0 < len(key) <= 12:
                return key, value
            return None
    return None


def estimate_rx_duplicate_rate(content: str) -> EstimatorResult:
    """处方行重复率：去掉表头后的数据行里重复行占比。"""
    rows = [line.strip() for line in content.splitlines() if line.strip()]
    samples = rows[1:] if rows else []
    sample_size = len(samples)
    if sample_size < MIN_SAMPLE_SIZE:
        return None, sample_size
    return _ratio(len(set(samples)), sample_size), sample_size


def estimate_order_invalid_line_ratio(content: str) -> EstimatorResult:
    """空行无效行占比：空白行、页尾合计行占全部物理行的比例。"""
    lines = content.splitlines()
    sample_size = len(lines)
    if sample_size < MIN_SAMPLE_SIZE:
        return None, sample_size
    invalid = 0
    for line in lines:
        if not line.strip():
            invalid += 1
            continue
        cells = _split_row(line)
        if cells and _is_footer(cells[0]):
            invalid += 1
    return round(invalid / sample_size, 6), sample_size


def estimate_lab_json_key_redundancy(content: str) -> EstimatorResult:
    """检验 JSON 键值冗余：递归键出现次数中重复出现部分的占比。"""
    try:
        value = json.loads(content)
    except (ValueError, TypeError):
        return None, 0
    keys: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                keys.append(str(key))
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(value)
    sample_size = len(keys)
    if sample_size < MIN_SAMPLE_SIZE:
        return None, sample_size
    return _ratio(len(set(keys)), sample_size), sample_size


def estimate_allergy_entry_density(content: str) -> EstimatorResult:
    """过敏史条目密度：重复条目（同标签同值）在全部条目中的占比。"""
    entries: list[str] = []
    for line in content.splitlines():
        if not line.strip():
            continue
        parsed = _label_value(line)
        entries.append(f"{parsed[0]}={parsed[1]}" if parsed else line.strip())
    sample_size = len(entries)
    if sample_size < MIN_SAMPLE_SIZE:
        return None, sample_size
    return _ratio(len(set(entries)), sample_size), sample_size


def estimate_narrative_ngram_repeat_rate(content: str) -> EstimatorResult:
    """病历散文 n-gram 重复率：三元字符片段的重复占比（先去全部空白）。"""
    text = "".join(content.split())
    grams = [text[index : index + 3] for index in range(max(0, len(text) - 2))]
    sample_size = len(grams)
    if sample_size < MIN_NGRAM_SAMPLE_SIZE:
        return None, sample_size
    return _ratio(len(set(grams)), sample_size), sample_size


#: 形态 → 估测器，编排器按路由结果分派
ESTIMATORS: dict[str, Callable[[str], EstimatorResult]] = {
    "external_rx": estimate_rx_duplicate_rate,
    "local_order": estimate_order_invalid_line_ratio,
    "lab_json": estimate_lab_json_key_redundancy,
    "allergy": estimate_allergy_entry_density,
    "narrative": estimate_narrative_ngram_repeat_rate,
}


def estimate_for_route(route: str, content: str) -> EstimatorResult:
    """按形态分派估测器；unknown 形态返回 ``(None, 0)`` 表示判不了。"""
    estimator = ESTIMATORS.get(route)
    if estimator is None:
        return None, 0
    return estimator(content)


#: 语义化别名，便于按估测器本名调用
estimate_prescription_duplicate_rate = estimate_rx_duplicate_rate
estimate_invalid_line_ratio = estimate_order_invalid_line_ratio
estimate_lab_key_redundancy = estimate_lab_json_key_redundancy
estimate_allergy_repeat_density = estimate_allergy_entry_density
estimate_ngram_repeat_rate = estimate_narrative_ngram_repeat_rate


__all__ = [
    "MIN_SAMPLE_SIZE",
    "MIN_NGRAM_SAMPLE_SIZE",
    "EstimatorResult",
    "estimate_rx_duplicate_rate",
    "estimate_order_invalid_line_ratio",
    "estimate_lab_json_key_redundancy",
    "estimate_allergy_entry_density",
    "estimate_narrative_ngram_repeat_rate",
    "ESTIMATORS",
    "estimate_for_route",
]
