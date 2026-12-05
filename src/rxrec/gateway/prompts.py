"""两类模型提示词契约与结构化输出的 schema 校验。

院内模型只承担规则做不了的两件事：**表述归一**与**候选召回**。它不产出临床结论，
不推进任何业务状态；一旦模型输出无法解析、字段不合规或行号越界，就按
``undecidable`` 处理，绝不猜。

提示词正文与 :data:`JUDGEMENTS_SCHEMA` 是同一份字段契约的两种表达：
提示词逐字段列出名字，schema 逐字段约束类型，:data:`JUDGEMENT_FIELDS` 是供一致性
自检使用的唯一字段清单。
"""

from __future__ import annotations

import jsonschema

from rxrec.engine.errors import RxrecError

#: 结构化输出的九个字段（提示词与 schema 都以此为准）
JUDGEMENT_FIELDS: tuple[str, ...] = (
    "source",
    "line_no",
    "drug_normalized",
    "issue_type",
    "severity",
    "candidate_basis_id",
    "reason",
    "confidence",
    "needs_manual_review",
)

#: 问题类型取值域：规则表里已落盘的算子 + 候选扩展位
ISSUE_TYPES: tuple[str, ...] = (
    "cross_org_duplicate",
    "dose_conflict",
    "interaction",
    "contraindication",
    "indication_mismatch",
    "other",
)

#: 严重程度取值域（与规则表 `severity` 口径一致）
SEVERITIES: tuple[str, ...] = ("high", "medium", "low")

#: 判不了的固定取值：模型不得输出别的"结论态"
UNDECIDABLE = "undecidable"

#: 单条 judgement  jsonschema：类型与取值域都钉死，多一个字段也算违约
_JUDGEMENT_ITEM_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "source": {"type": "string", "minLength": 1},
        "line_no": {"type": "integer", "minimum": 0},
        "drug_normalized": {"type": "string", "minLength": 1},
        "issue_type": {"type": "string", "enum": list(ISSUE_TYPES)},
        "severity": {"type": "string", "enum": list(SEVERITIES)},
        "candidate_basis_id": {"type": "string", "pattern": r"^[A-Z]\d+$"},
        "reason": {"type": "string", "minLength": 1},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "needs_manual_review": {"type": "boolean"},
    },
    "required": list(JUDGEMENT_FIELDS),
    "additionalProperties": False,
}

#: 完整响应 schema：只接受 {"judgements": [...]} 这一个外壳
JUDGEMENTS_SCHEMA: dict[str, object] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "rxrec-model-judgements",
    "type": "object",
    "properties": {
        "judgements": {
            "type": "array",
            "items": _JUDGEMENT_ITEM_SCHEMA,
        }
    },
    "required": ["judgements"],
    "additionalProperties": False,
}


def _field_block() -> str:
    """由 schema 字段清单生成的提示词片段，避免两处字段名单漂移。"""
    descriptions = {
        "source": "证据所在材料文件名，必须来自本次给定材料",
        "line_no": "该材料内的物理行号，必须是给定材料的行号，不得编造",
        "drug_normalized": "归一后的药品表述（通用名/成分键），只写归一结果",
        "issue_type": f"问题类型，取值域 {list(ISSUE_TYPES)}",
        "severity": f"严重程度，取值域 {list(SEVERITIES)}",
        "candidate_basis_id": "候选依据规则号，如 C1；只召回规则号，不改写依据条款",
        "reason": "归一或召回的理由，写可核对的对应关系，不写处置意见",
        "confidence": "0 到 1 之间的置信度数字",
        "needs_manual_review": "是否需要人工复核（布尔值）",
    }
    lines = ["输出是 JSON 对象，唯一顶层字段 judgements，其每个元素必须且只能包含以下九项："]
    for name in JUDGEMENT_FIELDS:
        lines.append(f"- {name}：{descriptions[name]}")
    return "\n".join(lines)


#: 院内约束：两处提示词共用；措辞刻意避开具体处置类词汇，只限定任务边界
_SHARED_RULES = (
    "院内约束：\n"
    "1. 你只做表述归一与候选召回，不输出诊断结论、不输出用药处置意见、不输出处方意见。\n"
    "2. 行号必须引用本次给定材料里真实存在的行；判不了就输出 undecidable，不猜测、不补行号。\n"
    "3. 你的输出不会推进任何业务状态，只是供药师复核的候选信息。"
)

_PROMPT_HEADER = (
    "你是院内用药重整审查系统的辅助模块。材料以原文行呈现，每行带材料名与物理行号。\n"
    + _SHARED_RULES
    + "\n"
    + _field_block()
)

#: 表述归一：把自由写法映射成可比的成分键，并给出可回指的行号
PROMPT_NORMALIZE = (
    _PROMPT_HEADER
    + "\n\n任务：对给定材料里的药品表述做归一。只输出归一结果及其行号证据；"
    "分数剂量、单位混写、频次别名等若无法可靠归一，输出 undecidable，不要猜。"
)

#: 候选召回：从给定规则号里召回与本批材料相关的候选依据
PROMPT_RECALL = (
    _PROMPT_HEADER
    + "\n\n任务：从给定规则号中召回可能适用的候选依据，并写明对应的材料行号。"
    "规则号不在给定集合内、或行号无法确认时，输出 undecidable，不要猜。"
)


class JudgementRejected(RxrecError):
    """一条模型输出被拒（违约或证据越界），按 undecidable 处理。"""

    def __init__(self, reason: str, *, index: int | None = None) -> None:
        where = "" if index is None else f"第 {index + 1} 条"
        super().__init__(
            f"模型输出被拒（{reason}），该条按 undecidable 处理{where}",
            hint="不采纳不可解析或证据越界的模型输出，改由人工复核",
        )
        self.reason = reason
        self.index = index


def _invalid(index: int, reason: str, detail: str = "") -> dict[str, object]:
    """构造一条被拒记录；detail 只记字段名与校验类别，不回显模型载荷。"""
    row: dict[str, object] = {
        "index": index,
        "reason": reason,
        "verdict": UNDECIDABLE,
    }
    if detail:
        row["detail"] = detail
    return row


def validate_judgements(
    payload: dict,
    valid_lines: set[tuple[str, int]],
) -> tuple[list[dict], list[dict]]:
    """逐条校验模型输出。

    校验分两层：

    1. 字段层——九项必填、枚举/类型/范围合规（jsonschema）；
    2. 证据层——``(source, line_no)`` 必须落在本次给定材料的行号集合里，
       越界即认为模型编造行号，该条判 ``undecidable``。

    :returns: ``(valid, invalid)``。invalid 中每条都带 ``verdict=undecidable``
       与拒因，供调用方落审计；valid 中只放完全合规的条目。
    """
    valid: list[dict] = []
    invalid: list[dict] = []

    if not isinstance(payload, dict):
        return valid, [_invalid(-1, "payload_not_object")]
    judgements = payload.get("judgements")
    if not isinstance(judgements, list):
        return valid, [_invalid(-1, "judgements_not_array")]
    if set(payload) != {"judgements"}:
        return valid, [_invalid(-1, "unexpected_top_level_field")]

    validator = jsonschema.Draft202012Validator(_JUDGEMENT_ITEM_SCHEMA)
    for index, item in enumerate(judgements):
        errors = sorted(validator.iter_errors(item), key=lambda err: list(err.path))
        if errors:
            # 只记字段名与校验类别，不把模型载荷写进原因（异常消息与载荷不入日志）
            paths = [".".join(str(part) for part in err.path) or "<root>" for err in errors]
            invalid.append(_invalid(index, "schema_violation", ",".join(sorted(set(paths)))))
            continue
        key = (item["source"], item["line_no"])
        if key not in valid_lines:
            invalid.append(_invalid(index, "evidence_out_of_range"))
            continue
        valid.append(item)

    return valid, invalid


__all__ = [
    "ISSUE_TYPES",
    "JUDGEMENT_FIELDS",
    "JUDGEMENTS_SCHEMA",
    "PROMPT_NORMALIZE",
    "PROMPT_RECALL",
    "SEVERITIES",
    "UNDECIDABLE",
    "JudgementRejected",
    "validate_judgements",
]
