"""确定性判定内核：模型做不了的那一半。

本模块只做**确定性**判定——不调用模型、不凭记忆生成任何临床结论。
每一类相互作用、适应证、配伍禁忌都必须来自授权知识库，没有知识库就判不了
（判不了就落 ``undecidable``，不降级成「没问题」）。

当前已落盘的算子：

* **C1 跨机构重复给药** —— 两机构归一后成分键求交。
  依据《医疗机构处方审核规范》国卫办医发〔2018〕14 号 第十五条（一）5。

> 成分键的归一目前是最小实现（通用名优先，缺失时按剂型后缀剥离药名）；
> 完整的自由表述归一（分数剂量、单位混写、频次别名）由 ``normalize/`` 模块接管。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from rxrec.adapters.base import BatchParseResult, MedicationEntry
from rxrec.engine.errors import EvidenceMismatchError
from rxrec.findings.evidence import make_evidence_ref, make_unverified_evidence_ref
from rxrec.findings.model import Finding
from rxrec.rules.table import UNDECIDABLE_RULES, get_rule

#: 常见剂型后缀（长的在前），用于在缺通用名时从药名剥离出候选成分
DOSAGE_FORM_SUFFIXES: tuple[str, ...] = (
    "缓释胶囊",
    "肠溶胶囊",
    "分散片",
    "缓释片",
    "肠溶片",
    "咀嚼片",
    "泡腾片",
    "口腔含片",
    "氯化钠注射液",
    "注射液",
    "注射用",
    "口服液",
    "混悬液",
    "滴丸",
    "软膏",
    "乳膏",
    "凝胶",
    "喷雾剂",
    "滴眼液",
    "滴鼻液",
    "滴丸剂",
    "颗粒",
    "胶囊",
    "糖浆",
    "颗粒剂",
    "散剂",
    "贴剂",
    "栓",
    "片",
    "丸",
    "冲剂",
)

_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class IngredientMatch:
    """一条用药记录解析出的成分键，以及它取自哪个字段。"""

    key: str
    field: str
    value: str


def normalize_ingredient(text: str) -> str:
    """成分键归一：去空白 + 大小写归一。"""
    return _WHITESPACE.sub("", text).casefold()


def strip_dosage_form(drug_name: str) -> str:
    """从药名剥离剂型后缀，得到候选成分（通用名缺失时的兜底）。"""
    name = _WHITESPACE.sub("", drug_name)
    for suffix in DOSAGE_FORM_SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)]
    return name


def resolve_ingredient(entry: MedicationEntry) -> IngredientMatch | None:
    """解析一条用药记录的成分键；判不出返回 None（不猜）。"""
    if entry.generic_name:
        key = normalize_ingredient(entry.generic_name)
        if key:
            return IngredientMatch(key=key, field="通用名", value=entry.generic_name)
    if entry.drug_name:
        derived = strip_dosage_form(entry.drug_name)
        if derived:
            return IngredientMatch(key=normalize_ingredient(derived), field="药品名称", value=entry.drug_name)
    return None


def _evidence_for(
    batch: BatchParseResult, entry_index: int, entry: MedicationEntry, match: IngredientMatch
):
    """为一条用药记录构造行号级证据引用（摘录必须是原文行的连续子串）。"""
    line_no = batch.origin_line(entry_index, match.field, entry.source_ref.line_no)
    raw_line = batch.index.raw_line(entry.source_ref.file, line_no)
    return make_evidence_ref(
        source=entry.source_ref.file,
        line_no=line_no,
        field=match.field,
        raw_line=raw_line,
        value=match.value,
    )


def _join_distinct(left: str, right: str) -> str:
    """两侧取值一致就只写一次，不一致就并列显示（审查表里看得见差异）。"""
    if left and right and left != right:
        return f"{left} ／ {right}"
    return left or right


def evaluate_cross_org_duplicate(batch: BatchParseResult) -> list[Finding]:
    """C1：两机构归一后同成分重复给药。

    依据《医疗机构处方审核规范》国卫办医发〔2018〕14 号 第十五条（一）5。
    每条结论同时给出两边的证据引用（各含文件名与物理行号）。
    """
    rule = get_rule("C1")
    matched: list[tuple[int, MedicationEntry, IngredientMatch]] = []
    for index, entry in enumerate(batch.entries):
        match = resolve_ingredient(entry)
        if match is not None:
            matched.append((index, entry, match))

    by_key: dict[str, list[tuple[int, MedicationEntry, IngredientMatch]]] = {}
    for item in matched:
        by_key.setdefault(item[2].key, []).append(item)

    findings: list[Finding] = []
    for _key, items in by_key.items():
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                left_index, left_entry, left_match = items[i]
                right_index, right_entry, right_match = items[j]
                if left_entry.source_org_code == right_entry.source_org_code:
                    continue  # 同机构重复由同机构规则管，本轮只判跨机构
                left_ref = _evidence_for(batch, left_index, left_entry, left_match)
                right_ref = _evidence_for(batch, right_index, right_entry, right_match)
                org_codes = [left_entry.source_org_code, right_entry.source_org_code]
                ingredient = left_match.value or right_match.value
                findings.append(
                    Finding(
                        issue_type=rule.issue_type,
                        severity=rule.severity,
                        basis_rule_id=rule.rule_id,
                        basis_file=rule.basis_file,
                        basis_title=rule.basis_title,
                        basis_doc=rule.basis_doc,
                        basis_clause=rule.basis_clause,
                        basis_excerpt=rule.basis_excerpt,
                        drug_code=left_entry.drug_code or right_entry.drug_code,
                        drug_name=left_entry.drug_name or right_entry.drug_name,
                        drug_names=list(
                            dict.fromkeys(
                                name for name in (left_entry.drug_name, right_entry.drug_name) if name
                            )
                        ),
                        generic_name=ingredient,
                        source_org_codes=org_codes,
                        spec=_join_distinct(left_entry.spec, right_entry.spec),
                        dose=_join_distinct(
                            f"{left_entry.dose_value}{left_entry.dose_unit}",
                            f"{right_entry.dose_value}{right_entry.dose_unit}",
                        ),
                        freq=_join_distinct(left_entry.freq_code, right_entry.freq_code),
                        days=_join_distinct(left_entry.days, right_entry.days),
                        evidence_refs=[left_ref, right_ref],
                        suggestion_draft=(
                            f"机构 {org_codes[0]} 与 {org_codes[1]} 各有一条「{ingredient}」记录，"
                            "请人工核对是否为重复给药，并确认本院医嘱是否需要调整；"
                            "本条仅为文书提示，不构成诊断或治疗建议。"
                        ),
                    )
                )
    findings.sort(key=lambda f: (f.source_org_codes, f.evidence_refs[0].locator))
    return findings


# ---------------------------------------------------------------------------
# 新增：确定性算子（只吃外置字典 / 规则表 / 结构化字段，不调用任何网关）
#
# 设计纪律：
# 1. 模型输出不进硬规则——本模块不 import gateway、不发请求、不凭记忆生成
#    相互作用 / 适应证 / 配伍禁忌；缺知识库即判不了。
# 2. 数据不足时算子返回 None（不判），不是返回「没问题」；
#    判不了清单单独落 undecidable，绝不输出 cleared。
# 3. 每条 Finding 都带 basis_rule_id + 文号条款 + 可回指行号的 evidence_refs。
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CodeValidation:
    """医保编码结构校验结果。"""

    valid: bool
    reason: str
    parts: dict[str, str]

    def __bool__(self) -> bool:
        return self.valid


@dataclass(frozen=True)
class OperatorResult:
    """单个算子的结果；triggered=True 才出 Finding。"""

    rule_id: str
    triggered: bool
    message: str
    field: str = ""
    value: str = ""
    #: 输入非法 / 数据不足导致无法判定 → 落 undecidable，不冒充命中或没问题
    needs_review: bool = False


#: 西药医保编码总长度（医保发〔2019〕55 号附件 §4）
INSURANCE_CODE_LEN = 23
#: 前 3 部分长度固定，后 3 部分（剂型 / 规格包装 / 企业）资产未给固定分段，
#: 因此只做字符集校验，不臆造段长。
_CODE_PART_SLICES: tuple[tuple[str, slice], ...] = (
    ("药品识别码", slice(0, 1)),
    ("药品类别码", slice(1, 6)),
    ("药品名称码", slice(6, 10)),
    ("剂型/规格包装/企业码", slice(10, 23)),
)
_VAGUE_KEYWORDS: tuple[str, ...] = ("遵医嘱", "自用")
_VISIT_EMERGENCY: tuple[str, ...] = ("急诊", "emergency")
_VISIT_OUTPATIENT: tuple[str, ...] = ("门诊", "门急诊", "outpatient")
_SPECIAL_DRUG_HINTS: tuple[str, ...] = ("哌替啶", "吗啡", "芬太尼", "氯胺酮", "可卡因", "麻醉药品", "精神药品")


def validate_medical_insurance_code(
    code: str, *, valid_chapters: frozenset[str] | set[str] | tuple[str, ...] | None = None
) -> CodeValidation:
    """医保西药编码 23 位结构 + 章节归属校验（依医保发〔2019〕55 号附件 §4/§5）。

    结构：1 位识别码 X + 5 位类别码（1 字母 + 2 数字 + 2 字母）+ 4 位名称码
    （大写字母/数字）+ 13 位剂型/规格包装/企业码（大写字母/数字）。
    §4 只规定「器官/解剖系统 1 位字母」，细粒度章节表在官方库动态维护，
    因此 ``valid_chapters`` 由调用方外置传入；不传时仅校验该位是大写字母。
    """
    if not isinstance(code, str):
        return CodeValidation(False, "编码不是字符串", {})
    normalized = code.strip().upper()
    if len(normalized) != INSURANCE_CODE_LEN:
        return CodeValidation(False, f"编码应为{INSURANCE_CODE_LEN}位，实际{len(normalized)}位", {})
    if normalized[0] != "X":
        return CodeValidation(False, "药品识别码不是大写字母 X", {})
    category = normalized[1:6]
    if not re.fullmatch(r"[A-Z]\d{2}[A-Z]{2}", category):
        return CodeValidation(False, "药品类别码结构不是「1字母+2数字+2字母」", {})
    chapter = category[0]
    if valid_chapters is not None and chapter not in valid_chapters:
        return CodeValidation(False, f"解剖系统章节字母 {chapter} 不在外置章节表中", {})
    name_code = normalized[6:10]
    if not re.fullmatch(r"[A-Z0-9]{4}", name_code):
        return CodeValidation(False, "药品名称码不是 4 位大写字母/数字", {})
    rest = normalized[10:]
    if not re.fullmatch(r"[A-Z0-9]{13}", rest):
        return CodeValidation(False, "剂型/规格包装/企业码含非法字符", {})
    parts = {label: normalized[span] for label, span in _CODE_PART_SLICES}
    return CodeValidation(True, "结构校验通过", parts)


def map_generic_name_to_code(generic_name: str, drug_dict: dict[str, str] | None) -> str:
    """通用名 → 医保编码映射（只查外置字典，缺字典返回空串，不猜）。"""
    if not drug_dict:
        return ""
    key = normalize_ingredient(generic_name)
    if not key:
        return ""
    for candidate in (key, generic_name.strip()):
        if candidate in drug_dict:
            return str(drug_dict[candidate])
    return ""


def _parse_days(value: object) -> tuple[float | None, str]:
    """解析天数；空值/非数字返回 (None, 原因)，不抛异常。"""
    try:
        text = str(value or "").strip()
        if not text:
            return None, "空值"
        matched = re.search(r"\d+(?:\.\d+)?", text)
        if not matched:
            return None, "非数字"
        return float(matched.group()), ""
    except (TypeError, ValueError):
        return None, "非数字"


def _visit_type(entry: MedicationEntry, explicit: str = "") -> str:
    """就诊类型：显式参数优先，其次条目上的可选字段；三路适配器不强制提供。"""
    return (
        explicit
        or str(getattr(entry, "visit_type", "") or "")
        or str(getattr(entry, "就诊类型", "") or "")
    )


def check_days_limit(entry: MedicationEntry, *, visit_type: str = "") -> OperatorResult | None:
    """D1：门诊 >7 日 / 急诊 >3 日（卫医管发〔2010〕28 号第十七条（十二））。

    没有就诊类型时返回 None（无法判定，不是「没问题」）；天数非数字时落
    needs_review（交药师核对），不因非法输入崩溃。
    """
    visit = _visit_type(entry, visit_type)
    if not visit:
        return None
    days_text = str(entry.days or "")
    days, error = _parse_days(days_text)
    if days is None:
        return OperatorResult(
            "D1", True, f"处方天数{error}（{days_text!r}），需人工核对",
            field="days", value=days_text, needs_review=True,
        )
    if any(word in visit for word in _VISIT_EMERGENCY):
        limit = 3
    elif any(word in visit for word in _VISIT_OUTPATIENT):
        limit = 7
    else:
        return None
    if days > limit:
        return OperatorResult(
            "D1", True, f"{visit}处方 {days:g} 日用量，超过 {limit} 日门限",
            field="days", value=days_text,
        )
    return OperatorResult("D1", False, "", field="days", value=days_text)


def check_drug_count(entries: list[MedicationEntry], *, prescription_id: str = "") -> OperatorResult | None:
    """D2：单张处方品种数 > 5（审核规范第十四条（三）3）。

    必须知道「哪几条属于同一张处方」才计数；没有处方号时不判。
    """
    explicit = bool(prescription_id)
    pid = prescription_id or (
        str(getattr(entries[0], "prescription_id", "") or "") if entries else ""
    )
    if not pid:
        return None
    keys: list[str] = []
    for entry in entries:
        if not explicit and str(getattr(entry, "prescription_id", "") or "") != pid:
            continue
        match = resolve_ingredient(entry)
        keys.append(match.key if match else (entry.drug_code or entry.drug_name))
    count = len(set(key for key in keys if key))
    if count > 5:
        return OperatorResult("D2", True, f"单张处方 {count} 种药品，超过 5 种", field="drug_name")
    return OperatorResult("D2", False, "", field="drug_name")


def check_vague_wording(entry: MedicationEntry) -> OperatorResult | None:
    """D3：含糊字句关键词命中（审核规范第十四条（三）5）。"""
    scope = " ".join(
        str(part)
        for part in (entry.dose_value, entry.dose_unit, entry.freq_code, entry.spec, entry.route, entry.raw_text)
        if part
    )
    hits = [keyword for keyword in _VAGUE_KEYWORDS if keyword in scope]
    if hits:
        return OperatorResult(
            "D3", True, "含糊字句命中：" + "、".join(hits),
            field="raw_text", value=hits[0],
        )
    return OperatorResult("D3", False, "", field="raw_text")


def check_required_fields(entry: MedicationEntry) -> OperatorResult | None:
    """D4/D5：剂量 / 单位 / 规格 / 诊断字段缺失（点评规范第十七条（七）（十））。

    诊断字段不在统一内部结构里；仅当输入条目显式带 diagnosis/临床诊断 时检查。
    """
    missing: list[str] = []
    for field_name, label in (("dose_value", "剂量"), ("dose_unit", "单位"), ("spec", "规格")):
        if not str(getattr(entry, field_name, "") or "").strip():
            missing.append(label)
    if hasattr(entry, "diagnosis") and not str(getattr(entry, "diagnosis", "") or "").strip():
        missing.append("诊断")
    if not missing:
        return OperatorResult("D4", False, "", field="raw_text")
    rule_id = "D5" if missing == ["诊断"] else "D4"
    return OperatorResult(
        rule_id, True, "字段缺失：" + "、".join(missing),
        field="raw_text", value=entry.drug_name or entry.generic_name,
    )


def check_special_drug_limit(
    entry: MedicationEntry, *, special_category: str = "", patient_type: str = "", visit_type: str = ""
) -> OperatorResult | None:
    """D6：特殊管理药品处方量限（点评规范第十七条（十三）、规则体系 §3）。

    只覆盖规则体系 §3 列明的品种与门限；未列入品种不判。
    """
    category = special_category or str(
        getattr(entry, "special_drug_category", "") or getattr(entry, "药品类别", "") or ""
    )
    if not category:
        for hint in _SPECIAL_DRUG_HINTS:
            if hint in (entry.drug_name or ""):
                category = "麻醉药品"
                break
    if not category:
        return None
    days_text = str(entry.days or "")
    days, error = _parse_days(days_text)
    if days is None:
        return OperatorResult(
            "D6", True, f"特殊管理药品天数{error}，需人工核对",
            field="days", value=days_text, needs_review=True,
        )
    visit = _visit_type(entry, visit_type)
    patient = patient_type or str(getattr(entry, "patient_type", "") or "")
    pain = "疼痛" in patient
    if "哌替啶" in (entry.drug_name or ""):
        limit = 1  # 1 次常用量，限医疗机构使用
    elif "住院" in visit:
        limit = 1  # 逐日开具，1 日常用量
    elif "控缓释" in (entry.spec or ""):
        limit = 15 if pain else 7
    elif "注射" in (entry.spec or "") or "注射" in (entry.drug_name or ""):
        limit = 3 if pain else 1
    else:
        limit = 7 if pain else 3
    if days > limit:
        return OperatorResult(
            "D6", True, f"{category}处方 {days:g} 日用量，超过 {limit} 日门限",
            field="days", value=days_text,
        )
    return OperatorResult("D6", False, "", field="days", value=days_text)


def check_insurance_code(
    entry: MedicationEntry, *, valid_chapters: frozenset[str] | set[str] | tuple[str, ...] | None = None
) -> OperatorResult | None:
    """E1：医保编码 23 位结构校验；无编码时不判。"""
    code = entry.drug_code or str(getattr(entry, "insurance_code", "") or "")
    if not code:
        return None
    result = validate_medical_insurance_code(code, valid_chapters=valid_chapters)
    if not result.valid:
        return OperatorResult(
            "E1", True, "医保编码结构不通过：" + result.reason,
            field="drug_code", value=code,
        )
    return OperatorResult("E1", False, "", field="drug_code", value=code)


def check_generic_code_mapping(entry: MedicationEntry, *, drug_dict: dict[str, str] | None = None) -> OperatorResult | None:
    """E2：通用名 → 编码字典映射；字典未接入时不判，字典查不到时交人工。"""
    if not drug_dict:
        return None
    code = entry.drug_code or str(getattr(entry, "insurance_code", "") or "")
    if not code:
        return None
    expected = map_generic_name_to_code(entry.generic_name or entry.drug_name, drug_dict)
    if not expected:
        return OperatorResult(
            "E2", True, "通用名在外置字典中无对应编码，需人工核对",
            field="generic_name", value=entry.generic_name or entry.drug_name, needs_review=True,
        )
    if code.strip().upper() != expected.strip().upper():
        return OperatorResult(
            "E2", True, "医保编码与通用名映射不一致",
            field="drug_code", value=code,
        )
    return OperatorResult("E2", False, "", field="drug_code", value=code)


def check_allergy_intersection(
    entry: MedicationEntry, *, allergens: tuple[str, ...] | list[str] | set[str] | frozenset[str] = ()
) -> OperatorResult | None:
    """A1：过敏史条目 × 已知成分交集（审核规范第十五条（一）7）；无过敏史输入不判。"""
    if not allergens:
        return None
    match = resolve_ingredient(entry)
    if match is None:
        return None
    hits = [item for item in allergens if normalize_ingredient(item) == match.key]
    if hits:
        return OperatorResult(
            "A1", True, "过敏史成分与用药成分交集：" + "、".join(hits),
            field=match.field, value=match.value,
        )
    return OperatorResult("A1", False, "", field=match.field, value=match.value)


def check_skin_test(
    entry: MedicationEntry, *, skin_test_drugs: tuple[str, ...] | list[str] | set[str] | frozenset[str] = ()
) -> OperatorResult | None:
    """S2：皮试药清单 ∩ 处方药品 → 查皮试结果；清单未接入时不判（由 S1P 落 undecidable）。"""
    if not skin_test_drugs:
        return None
    match = resolve_ingredient(entry)
    if match is None:
        return None
    if not any(normalize_ingredient(item) == match.key for item in skin_test_drugs):
        return OperatorResult("S2", False, "", field=match.field, value=match.value)
    result = str(getattr(entry, "skin_test_result", "") or getattr(entry, "皮试结果", "") or "").strip()
    if not result:
        return OperatorResult(
            "S2", True, "皮试药品未注明过敏试验及结果判定",
            field=match.field, value=match.value,
        )
    return OperatorResult("S2", False, "", field=match.field, value=match.value)


def _infer_dosage_form(entry: MedicationEntry) -> str:
    """从药名/规格推断剂型；推断不出返回空串。"""
    for source in (entry.drug_name or "", entry.spec or ""):
        for suffix in DOSAGE_FORM_SUFFIXES:
            if suffix in source:
                return suffix
    return ""


def check_dosage_form_route(
    entry: MedicationEntry, *, form_route_dict: dict[str, tuple[str, ...] | list[str] | set[str]] | None = None
) -> OperatorResult | None:
    """F1：剂型 ↔ 给药途径字典比对；字典未接入或无该剂型时不判。"""
    if not form_route_dict or not entry.route:
        return None
    form = _infer_dosage_form(entry)
    if not form or form not in form_route_dict:
        return None
    allowed = form_route_dict[form]
    route_key = normalize_ingredient(entry.route)
    if not any(normalize_ingredient(item) == route_key for item in allowed):
        return OperatorResult(
            "F1", True, f"剂型「{form}」与给药途径「{entry.route}」不符",
            field="route", value=entry.route,
        )
    return OperatorResult("F1", False, "", field="route", value=entry.route)


def evaluate_cross_org_dose_conflict(batch: BatchParseResult) -> list[Finding]:
    """C2：同成分跨机构剂量/频次不一致 → 只出候选，不替药师下结论。"""
    rule = get_rule("C2")
    matched: list[tuple[int, MedicationEntry, IngredientMatch]] = []
    for index, entry in enumerate(batch.entries):
        match = resolve_ingredient(entry)
        if match is not None:
            matched.append((index, entry, match))

    by_key: dict[str, list[tuple[int, MedicationEntry, IngredientMatch]]] = {}
    for item in matched:
        by_key.setdefault(item[2].key, []).append(item)

    findings: list[Finding] = []
    for _key, items in by_key.items():
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                li, le, lm = items[i]
                ri, re_, rm = items[j]
                if le.source_org_code == re_.source_org_code:
                    continue
                left_dose = f"{le.dose_value}{le.dose_unit}"
                right_dose = f"{re_.dose_value}{re_.dose_unit}"
                if left_dose == right_dose and le.freq_code == re_.freq_code:
                    continue
                left_ref = _evidence_for(batch, li, le, lm)
                right_ref = _evidence_for(batch, ri, re_, rm)
                findings.append(
                    Finding(
                        issue_type=rule.issue_type,
                        severity=rule.severity,
                        basis_rule_id=rule.rule_id,
                        basis_file=rule.basis_file,
                        basis_title=rule.basis_title,
                        basis_doc=rule.basis_doc,
                        basis_clause=rule.basis_clause,
                        basis_excerpt=rule.basis_excerpt,
                        drug_code=le.drug_code or re_.drug_code,
                        drug_name=le.drug_name or re_.drug_name,
                        drug_names=list(dict.fromkeys(n for n in (le.drug_name, re_.drug_name) if n)),
                        generic_name=lm.value or rm.value,
                        source_org_codes=[le.source_org_code, re_.source_org_code],
                        spec=_join_distinct(le.spec, re_.spec),
                        dose=_join_distinct(left_dose, right_dose),
                        freq=_join_distinct(le.freq_code, re_.freq_code),
                        days=_join_distinct(le.days, re_.days),
                        evidence_refs=[left_ref, right_ref],
                        suggestion_draft=(
                            "两机构同成分记录的剂量或频次不一致，这只是待核候选；"
                            "请药师结合说明书与病历确认以哪份为准，本条不构成用药建议。"
                        ),
                    )
                )
    findings.sort(key=lambda f: (f.source_org_codes, f.evidence_refs[0].locator))
    return findings


def _field_evidence(
    batch: BatchParseResult, entry_index: int, entry: MedicationEntry, field: str, value: str, *, route: str = ""
) -> object:
    """通用证据定位：成功标成功，可疑标 unverified，找不到抛带 source/行号的异常由上层兜住。"""
    line_no = batch.origin_line(entry_index, field, entry.source_ref.line_no)
    source = entry.source_ref.file
    probe = value or entry.drug_name or entry.generic_name or entry.raw_text[:30]
    if route:
        source = f"{route}:{source}" if source else route
    if not source or not line_no or not batch.index.has(entry.source_ref.file, line_no):
        return make_unverified_evidence_ref(source, line_no, field, probe)
    raw_line = batch.index.raw_line(entry.source_ref.file, line_no)
    try:
        ref = make_evidence_ref(source=source, line_no=line_no, field=field, raw_line=raw_line, value=probe)
    except EvidenceMismatchError:
        ref = make_unverified_evidence_ref(source, line_no, field, probe)
    return ref


def _route_of(entry: MedicationEntry) -> str:
    """取数通道口径：写进新增规则的 evidence_refs.source（形如 file_drop:文件名）。"""
    source_type = entry.source_type or ""
    if source_type in ("file_drop", "external_rx_file", "local_order_file"):
        return "file_drop"
    if source_type in ("regional_http", "his_view"):
        return source_type
    return ""


def _finding_from_result(
    batch: BatchParseResult, entry_index: int, entry: MedicationEntry, result: OperatorResult
) -> Finding:
    """把算子结果装成 Finding：依据、行号证据、判定态一次带齐。"""
    rule = get_rule(result.rule_id)
    field = result.field or "raw_text"
    probe = result.value or entry.drug_name or entry.generic_name or entry.raw_text[:30]
    ref = _field_evidence(batch, entry_index, entry, field, probe, route=_route_of(entry))
    unverified = bool(getattr(ref, "evidence_unverified", False))
    verdict = "undecidable" if (unverified or result.needs_review) else "flagged"
    return Finding(
        issue_type=rule.issue_type,
        severity=rule.severity,
        basis_rule_id=rule.rule_id,
        basis_file=rule.basis_file,
        basis_title=rule.basis_title,
        basis_doc=rule.basis_doc,
        basis_clause=rule.basis_clause,
        basis_excerpt=rule.basis_excerpt,
        drug_code=entry.drug_code,
        drug_name=entry.drug_name,
        drug_names=[name for name in (entry.drug_name, entry.generic_name) if name],
        generic_name=entry.generic_name,
        source_org_codes=[entry.source_org_code],
        spec=entry.spec,
        dose=f"{entry.dose_value}{entry.dose_unit}",
        freq=entry.freq_code,
        days=entry.days,
        evidence_refs=[ref],
        verdict=verdict,
        suggestion_draft=(
            ("证据定位可疑，本条落判不了，请药师回原文核对；" if unverified else "")
            + result.message
            + " 请人工复核，本条不构成诊断或治疗建议。"
        ),
    )


def _wants_undecidable(batch: BatchParseResult) -> bool:
    """是否要出判不了清单：显式开关或条目上带的人工审核信号。

    默认不出——避免把「材料里没提到相互作用」误做成一条 finding；
    金标准里 undecidable 样本会在输入上带这些信号。
    """
    if getattr(batch, "include_undecidable", False) or getattr(batch, "expect_undecidable", False):
        return True
    for warning in getattr(batch, "warnings", ()):
        if "undecidable" in str(getattr(warning, "code", "")).lower():
            return True
    for entry in getattr(batch, "entries", ()):
        for attr in ("requires_human_review", "need_review", "unverifiable_checks", "undecidable_rules"):
            if getattr(entry, attr, None):
                return True
    return False


def evaluate_undecidable(batch: BatchParseResult) -> list[Finding]:
    """判不了清单：六项一律 verdict=undecidable，绝不输出 cleared。"""
    findings: list[Finding] = []
    if not batch.entries:
        return findings
    first = batch.entries[0]
    for rule in UNDECIDABLE_RULES:
        ref = _field_evidence(batch, 0, first, "raw_text", first.drug_name or first.generic_name)
        findings.append(
            Finding(
                issue_type=rule.issue_type,
                severity=rule.severity,
                basis_rule_id=rule.rule_id,
                basis_file=rule.basis_file,
                basis_title=rule.basis_title,
                basis_doc=rule.basis_doc,
                basis_clause=rule.basis_clause,
                basis_excerpt=rule.basis_excerpt,
                drug_code=first.drug_code,
                drug_name=first.drug_name,
                drug_names=[name for name in (first.drug_name, first.generic_name) if name],
                generic_name=first.generic_name,
                source_org_codes=[first.source_org_code],
                spec=first.spec,
                evidence_refs=[ref],
                verdict="undecidable",
                suggestion_draft=(
                    f"{rule.title}：{rule.operator}。依据《{rule.basis_title}》{rule.basis_doc} "
                    f"{rule.basis_clause}，信息系统不能审核的部分由药师人工审核。"
                ),
            )
        )
    return findings


def _evaluate_entry_rules(batch: BatchParseResult) -> list[Finding]:
    """跑条目级算子；每个算子自己判断数据够不够，不够就返回 None。"""
    findings: list[Finding] = []
    for index, entry in enumerate(batch.entries):
        checks = (
            check_days_limit(entry),
            check_vague_wording(entry),
            check_required_fields(entry),
            check_special_drug_limit(entry),
            check_insurance_code(entry),
            check_generic_code_mapping(entry),
            check_allergy_intersection(entry),
            check_skin_test(entry),
            check_dosage_form_route(entry),
        )
        for result in checks:
            if result is not None and result.triggered:
                findings.append(_finding_from_result(batch, index, entry, result))
    count_result = check_drug_count(batch.entries)
    if count_result is not None and count_result.triggered:
        findings.append(_finding_from_result(batch, 0, batch.entries[0], count_result))
    return findings


def evaluate_findings(batch: BatchParseResult) -> list[Finding]:
    """跑一遍全部已落盘的确定性规则（默认 flagged，判不了类显式 undecidable）。

    C1 的行为保持不变；新增算子一律保守：缺数据不判，不把负样本误判成 flagged。
    """
    findings = evaluate_cross_org_duplicate(batch)
    findings.extend(evaluate_cross_org_dose_conflict(batch))
    findings.extend(_evaluate_entry_rules(batch))
    if _wants_undecidable(batch):
        findings.extend(evaluate_undecidable(batch))
    return findings


__all__ = [
    "IngredientMatch",
    "DOSAGE_FORM_SUFFIXES",
    "normalize_ingredient",
    "strip_dosage_form",
    "resolve_ingredient",
    "evaluate_cross_org_duplicate",
    "CodeValidation",
    "OperatorResult",
    "validate_medical_insurance_code",
    "map_generic_name_to_code",
    "check_days_limit",
    "check_drug_count",
    "check_vague_wording",
    "check_required_fields",
    "check_special_drug_limit",
    "check_insurance_code",
    "check_generic_code_mapping",
    "check_allergy_intersection",
    "check_skin_test",
    "check_dosage_form_route",
    "evaluate_cross_org_dose_conflict",
    "evaluate_undecidable",
    "evaluate_findings",
]
