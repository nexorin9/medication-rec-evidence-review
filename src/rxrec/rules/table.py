"""规则表：规则 + 依据（文件 + 文号 + 条款）+ 判定算子 + 可判定性。

每条判定都必须钉在官方依据上——没有依据的规则不许进硬规则表，
只能进待确认清单（标「经验推断」）。

依据来源（domain/ 资产层，可逐条回查）：

* ``domain/corpus/prescribing/rx_review_spec_full_医疗机构处方审核规范全文转载.html``
  · 国卫办医发〔2018〕14 号 · 第十四条（三）/ 第十五条（一）1–9 / 第六条
* ``domain/corpus/prescribing/rx_comment_spec_2010_医院处方点评管理规范试行.html``
  · 卫医管发〔2010〕28 号 · 第十七条 / 第十八条
* ``domain/rules/处方审核规则体系.md`` §3 / §4 / §5（合并版摘要，以官方原文为准）
* ``domain/dictionaries/医保编码规则_ICD与药品.md`` §4 / §5（医保发〔2019〕55 号附件）

> 口径修正（必须遵守）：``domain/rules/处方审核规则体系.md`` §1 写「适宜性审核七项」，
> 官方原文第十五条（一）实际列 **9** 项（1 适应证、2 皮试、3 剂量用法与总量、
> 4 剂型途径、5 重复给药与相互作用、6 配伍禁忌、7 用药禁忌、8 溶媒与给药速度、
> 9 其他不适宜）。本规则表一律以官方 1–9 为准，域规则文件只视为合并版摘要。
>
> 点评规范语料是繁体转录，本表的 ``basis_excerpt`` 用对应官方简体条文表述；
> 条款号与文号逐字取自资产，未编造条款或文号。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

#: 规则表版本；内容变更即 +1（写进导出包 manifest，便于批次之间比对依据版本）
RULESET_VERSION = "2026.11.18-2"


@dataclass(frozen=True)
class Rule:
    """一条规则：做什么、依据是什么、能不能判、错了多严重。"""

    rule_id: str
    title: str
    issue_type: str
    basis_file: str
    basis_title: str
    basis_doc: str
    basis_clause: str
    basis_excerpt: str
    operator: str
    decidability: str
    severity: str

    @property
    def basis_text(self) -> str:
        return f"《{self.basis_title}》{self.basis_doc} {self.basis_clause}"


#: 依据文件路径（相对 round 根的 domain/ 资产）
SPEC_FILE = "domain/corpus/prescribing/rx_review_spec_full_医疗机构处方审核规范全文转载.html"
COMMENT_FILE = "domain/corpus/prescribing/rx_comment_spec_2010_医院处方点评管理规范试行.html"
LOCAL_RULE_FILE = "domain/rules/处方审核规则体系.md"
CODE_DICT_FILE = "domain/dictionaries/医保编码规则_ICD与药品.md"
ANTIBIOTIC_FILE = "domain/corpus/prescribing/antibiotic_guide_2015_full_抗菌药物临床应用指导原则2015年版全文.pdf"

#: 文号（只取资产中出现过的，不编造）
SPEC_DOC = "国卫办医发〔2018〕14号"
COMMENT_DOC = "卫医管发〔2010〕28号"
CODE_DOC = "医保发〔2019〕55号附件"
ANTIBIOTIC_DOC = "国卫办医发〔2015〕43号"


#: 六项「判不了」——依据审核规范第六条，一律落 undecidable，不输出 clear
UNDECIDABLE_BASIS_CLAUSE = "第六条"
UNDECIDABLE_BASIS_EXCERPT = (
    "药师是处方审核工作的第一责任人。药师应当对处方各项内容进行逐一审核。"
    "医疗机构可以通过相关信息系统辅助药师开展处方审核。"
    "对信息系统筛选出的不合理处方及信息系统不能审核的部分，应当由药师进行人工审核。"
)


#: 硬规则表：有明确官方依据，且可以由确定性算子执行
RULES: tuple[Rule, ...] = (
    Rule(
        rule_id="C1",
        title="跨机构重复给药",
        issue_type="cross_org_duplicate",
        basis_file=SPEC_FILE,
        basis_title="医疗机构处方审核规范",
        basis_doc=SPEC_DOC,
        basis_clause="第十五条（一）5",
        basis_excerpt=(
            "5.是否有重复给药和相互作用情况，包括西药、中成药、中成药与西药、"
            "中成药与中药饮片之间是否存在重复给药和有临床意义的相互作用；"
        ),
        operator="两机构归一后成分键求交（跨机构同成分重复给药）",
        decidability="可判定（归一后）",
        severity="high",
    ),
    Rule(
        rule_id="C2",
        title="跨机构剂量冲突候选",
        issue_type="cross_org_dose_conflict",
        basis_file=SPEC_FILE,
        basis_title="医疗机构处方审核规范",
        basis_doc=SPEC_DOC,
        basis_clause="第十五条（一）3",
        basis_excerpt="3.处方剂量、用法是否正确，单次处方总量是否符合规定；",
        operator="同成分跨机构 dose_value/freq_code 不等 → 只出候选，需人工复核",
        decidability="只出候选（不是结论）",
        severity="medium",
    ),
    Rule(
        rule_id="D1",
        title="处方总量门限（门诊>7/急诊>3）",
        issue_type="days_limit",
        basis_file=COMMENT_FILE,
        basis_title="医院处方点评管理规范（试行）",
        basis_doc=COMMENT_DOC,
        basis_clause="第十七条（十二）",
        basis_excerpt=(
            "无特殊情况下，门诊处方超过7日用量，急诊处方超过3日用量，"
            "慢性病、老年病或特殊情况下需要适当延长处方用量未注明理由的；"
        ),
        operator="days 数值与就诊类型门限比对（门诊>7 / 急诊>3）",
        decidability="可判定（纯数值）",
        severity="medium",
    ),
    Rule(
        rule_id="D2",
        title="单张处方品种数超过5种",
        issue_type="drug_count",
        basis_file=SPEC_FILE,
        basis_title="医疗机构处方审核规范",
        basis_doc=SPEC_DOC,
        basis_clause="第十四条（三）3；点评规范第十七条（十一）",
        basis_excerpt="开具西药、中成药处方，每一种药品应当另起一行，每张处方不得超过5种药品；",
        operator="同一张处方内去重后品种计数 > 5",
        decidability="可判定（纯计数）",
        severity="medium",
    ),
    Rule(
        rule_id="D3",
        title="含糊字句（遵医嘱/自用）",
        issue_type="vague_wording",
        basis_file=SPEC_FILE,
        basis_title="医疗机构处方审核规范",
        basis_doc=SPEC_DOC,
        basis_clause="第十四条（三）5；点评规范第十七条（八）",
        basis_excerpt=(
            "药品剂量、规格、用法、用量准确清楚，符合《处方管理办法》规定，"
            "不得使用“遵医嘱”“自用”等含糊不清字句；"
        ),
        operator="关键词集合命中（遵医嘱 / 自用）",
        decidability="可判定",
        severity="medium",
    ),
    Rule(
        rule_id="D4",
        title="剂量/规格/单位书写字段缺失",
        issue_type="required_fields_missing",
        basis_file=COMMENT_FILE,
        basis_title="医院处方点评管理规范（试行）",
        basis_doc=COMMENT_DOC,
        basis_clause="第十七条（七）",
        basis_excerpt="药品的剂量、规格、数量、单位等书写不规范或不清楚的；",
        operator="剂量值 / 剂量单位 / 规格字段缺失检查",
        decidability="可判定（结构）",
        severity="medium",
    ),
    Rule(
        rule_id="D5",
        title="未写临床诊断",
        issue_type="diagnosis_missing",
        basis_file=COMMENT_FILE,
        basis_title="医院处方点评管理规范（试行）",
        basis_doc=COMMENT_DOC,
        basis_clause="第十七条（十）",
        basis_excerpt="开具处方未写临床诊断或临床诊断书写不全的；",
        operator="诊断字段缺失检查（仅当输入材料带诊断字段时执行）",
        decidability="可判定（结构）",
        severity="medium",
    ),
    Rule(
        rule_id="D6",
        title="特殊管理药品处方量限",
        issue_type="special_drug_limit",
        basis_file=COMMENT_FILE,
        basis_title="医院处方点评管理规范（试行）",
        basis_doc=COMMENT_DOC,
        basis_clause="第十七条（十三）；规则体系§3",
        basis_excerpt=(
            "开具麻醉药品、精神药品、医疗用毒性药品、放射性药品等特殊管理药品处方"
            "未执行国家有关规定的；"
        ),
        operator="药品类别 × 处方类型 × 日量阈值（规则体系§3：麻/精一注射剂1次常用量等）",
        decidability="可判定（数值 + 类别）",
        severity="high",
    ),
    Rule(
        rule_id="E1",
        title="医保西药编码23位结构校验",
        issue_type="insurance_code_structure",
        basis_file=CODE_DICT_FILE,
        basis_title="医保编码规则：疾病诊断、手术操作、药品",
        basis_doc=CODE_DOC,
        basis_clause="§4 / §5",
        basis_excerpt=(
            "西药编码（23 位，6 部分）：1 药品识别码（1 位大写字母 X）；"
            "2 药品类别码（4 层级共 5 位：器官/解剖系统 1 位字母 + 药理学/治疗学分类 2 位数字"
            " + 化学/药理学分类 2 位字母）；3 药品名称码（拼音首字母码 + 名称码共 4 位）。"
            "编码校验第一层是结构校验（位数、字符集、章节归属）。"
        ),
        operator="23 位长度 + 6 部分字符集 + 章节归属校验",
        decidability="可判定（字典外置可更新）",
        severity="medium",
    ),
    Rule(
        rule_id="E2",
        title="通用名→医保编码字典映射",
        issue_type="generic_code_mapping",
        basis_file=CODE_DICT_FILE,
        basis_title="医保编码规则：疾病诊断、手术操作、药品",
        basis_doc=CODE_DOC,
        basis_clause="§5",
        basis_excerpt=(
            "编码校验的第二层是字典映射校验（编码存在于官方字典库）；"
            "全量字典数据在 code.nhsa.gov.cn 动态维护，落地产品应设计成字典表外置可更新。"
        ),
        operator="外置字典查表（通用名归一后映射），缺字典即不判",
        decidability="可判定（字典外置可更新）",
        severity="medium",
    ),
    Rule(
        rule_id="A1",
        title="过敏史成分交集",
        issue_type="allergy_ingredient_intersection",
        basis_file=SPEC_FILE,
        basis_title="医疗机构处方审核规范",
        basis_doc=SPEC_DOC,
        basis_clause="第十五条（一）7",
        basis_excerpt=(
            "7.是否有用药禁忌：儿童、老年人、孕妇及哺乳期妇女、脏器功能不全患者用药"
            "是否有禁忌使用的药物，患者用药是否有食物及药物过敏史禁忌证、诊断禁忌证、"
            "疾病史禁忌证与性别禁忌证；"
        ),
        operator="过敏史条目 × 已知成分集合求交（需外置过敏史输入）",
        decidability="部分可判定（需过敏史数据）",
        severity="high",
    ),
    Rule(
        rule_id="S2",
        title="皮试结果判定注明",
        issue_type="skin_test_result_missing",
        basis_file=SPEC_FILE,
        basis_title="医疗机构处方审核规范",
        basis_doc=SPEC_DOC,
        basis_clause="第十五条（一）2",
        basis_excerpt="2.规定必须做皮试的药品，是否注明过敏试验及结果的判定；",
        operator="皮试药清单 ∩ 处方药品 → 查皮试结果字段（清单未接入时落 undecidable）",
        decidability="部分可判定（需皮试药清单）",
        severity="high",
    ),
    Rule(
        rule_id="F1",
        title="剂型与给药途径适宜",
        issue_type="dosage_form_route",
        basis_file=SPEC_FILE,
        basis_title="医疗机构处方审核规范",
        basis_doc=SPEC_DOC,
        basis_clause="第十五条（一）4；点评规范第十八条（三）",
        basis_excerpt="4.选用剂型与给药途径是否适宜；",
        operator="剂型码 ↔ 途径码字典比对（需外置字典）",
        decidability="可判定（需剂型字典）",
        severity="medium",
    ),
)


#: 待确认清单：没有官方依据的「经验推断」，不混进 RULES 硬规则
PENDING_RULES: tuple[Rule, ...] = (
    Rule(
        rule_id="P1",
        title="不同通用名同类药重复的经验提示",
        issue_type="empirical_duplicate_hint",
        basis_file="",
        basis_title="",
        basis_doc="",
        basis_clause="",
        basis_excerpt="",
        operator="经验推断：药理同类但通用名不同的两药同时出现时提示（需药师确认阈值）",
        decidability="经验推断（待确认）",
        severity="low",
    ),
    Rule(
        rule_id="P2",
        title="跨机构剂量差异百分比阈值",
        issue_type="empirical_dose_delta",
        basis_file="",
        basis_title="",
        basis_doc="",
        basis_clause="",
        basis_excerpt="",
        operator="经验推断：剂量差异超过某百分比即提示（阈值无官方依据，待药师确认）",
        decidability="经验推断（待确认）",
        severity="low",
    ),
)


#: 判不了清单：有依据条款（第六条），但本轮资产不足以判定 → 一律 undecidable
UNDECIDABLE_RULES: tuple[Rule, ...] = (
    Rule(
        rule_id="S1",
        title="适应证是否相符",
        issue_type="indication_mismatch",
        basis_file=SPEC_FILE,
        basis_title="医疗机构处方审核规范",
        basis_doc=SPEC_DOC,
        basis_clause=UNDECIDABLE_BASIS_CLAUSE,
        basis_excerpt=UNDECIDABLE_BASIS_EXCERPT,
        operator="适应证知识库未接入（审核规范第十五条（一）1），交药师人工审核",
        decidability="判不了",
        severity="medium",
    ),
    Rule(
        rule_id="S5b",
        title="有临床意义的相互作用",
        issue_type="drug_interaction",
        basis_file=SPEC_FILE,
        basis_title="医疗机构处方审核规范",
        basis_doc=SPEC_DOC,
        basis_clause=UNDECIDABLE_BASIS_CLAUSE,
        basis_excerpt=UNDECIDABLE_BASIS_EXCERPT,
        operator="相互作用知识库未接入（审核规范第十五条（一）5），禁止凭记忆生成，交药师人工审核",
        decidability="判不了",
        severity="high",
    ),
    Rule(
        rule_id="S6",
        title="配伍禁忌",
        issue_type="incompatibility",
        basis_file=SPEC_FILE,
        basis_title="医疗机构处方审核规范",
        basis_doc=SPEC_DOC,
        basis_clause=UNDECIDABLE_BASIS_CLAUSE,
        basis_excerpt=UNDECIDABLE_BASIS_EXCERPT,
        operator="配伍禁忌知识库未接入（审核规范第十五条（一）6），禁止凭记忆生成，交药师人工审核",
        decidability="判不了",
        severity="high",
    ),
    Rule(
        rule_id="S8",
        title="溶媒与给药速度",
        issue_type="vehicle_infusion_speed",
        basis_file=SPEC_FILE,
        basis_title="医疗机构处方审核规范",
        basis_doc=SPEC_DOC,
        basis_clause=UNDECIDABLE_BASIS_CLAUSE,
        basis_excerpt=UNDECIDABLE_BASIS_EXCERPT,
        operator="院内溶媒/速度规则表未接入（审核规范第十五条（一）8），交药师人工审核",
        decidability="判不了",
        severity="medium",
    ),
    Rule(
        rule_id="N8",
        title="抗菌药物分级与适应证（判不了部分）",
        issue_type="antibiotic_grade_undecidable",
        basis_file=SPEC_FILE,
        basis_title="医疗机构处方审核规范",
        basis_doc=SPEC_DOC,
        basis_clause=UNDECIDABLE_BASIS_CLAUSE,
        basis_excerpt=UNDECIDABLE_BASIS_EXCERPT,
        operator="抗菌药物分级授权规则表未接入（国卫办医发〔2015〕43号），交药师人工审核",
        decidability="判不了",
        severity="medium",
    ),
    Rule(
        rule_id="S1P",
        title="皮试药清单未接入（判不了部分）",
        issue_type="skin_test_list_undecidable",
        basis_file=SPEC_FILE,
        basis_title="医疗机构处方审核规范",
        basis_doc=SPEC_DOC,
        basis_clause=UNDECIDABLE_BASIS_CLAUSE,
        basis_excerpt=UNDECIDABLE_BASIS_EXCERPT,
        operator="皮试药清单未接入（审核规范第十五条（一）2），交药师人工审核",
        decidability="判不了",
        severity="high",
    ),
)


def get_rule(rule_id: str) -> Rule:
    """按规则号取规则；硬规则表优先，其次判不了清单、待确认清单。"""
    for rule in (*RULES, *UNDECIDABLE_RULES, *PENDING_RULES):
        if rule.rule_id == rule_id:
            return rule
    raise KeyError(f"规则表里没有 {rule_id}")


def ruleset_fingerprint() -> str:
    """规则表内容指纹（写进导出包 manifest）。"""
    payload = json.dumps(
        [
            [r.rule_id, r.basis_file, r.basis_doc, r.basis_clause, r.operator, r.decidability, r.severity]
            for r in RULES
        ],
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


__all__ = [
    "Rule",
    "RULES",
    "PENDING_RULES",
    "UNDECIDABLE_RULES",
    "RULESET_VERSION",
    "get_rule",
    "ruleset_fingerprint",
    "SPEC_FILE",
    "COMMENT_FILE",
    "LOCAL_RULE_FILE",
    "CODE_DICT_FILE",
    "ANTIBIOTIC_FILE",
    "SPEC_DOC",
    "COMMENT_DOC",
    "CODE_DOC",
    "ANTIBIOTIC_DOC",
]
