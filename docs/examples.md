# 输出样例全集

> README 只留脱敏片段；本文放完整样例。所有样例均为脱敏合成数据，
> `patient_ref` 是假名，不含患者可识别明细。

## 终端跑批摘要

```
批次 PX-2026-0011-B-20261118-01
  来源 HOSP-A · 外院处方_脱敏样例.xlsx（外院处方）：10 行 → 6 条用药，4 行非用药
  来源 HOSP-B · 本院医嘱导出.csv（本院医嘱）：4 行 → 4 条用药，0 行非用药
  命中 1 条 · 解析 10 条用药 · 2 路来源 · 耗时 0.031 秒
  导出包 out/PX-2026-0011-B-20261118-01（6 件 + 原文留底 · 审计 1 条 · 脱敏自检 0 命中）
```

## review_table.csv 前几行（UTF-8 带 BOM）

```csv
序号,药品,规格,剂量,频次,疗程,来源,行号,冲突类型,严重度,依据条款,证据摘录,复核状态,复核人,备注
1,阿莫西林胶囊,0.25g,0.5g,qd,7天,HOSP-A + HOSP-B,外院处方_脱敏样例.xlsx:6；本院医嘱导出.csv:2,cross_org_duplicate,high,《医疗机构处方审核规范》国卫办医发〔2018〕14号 第十五条（一）5,阿莫西林胶囊,待确认,,机构 HOSP-A 与 HOSP-B 各有一条记录，请人工核对是否重复给药
```

固定 15 列列序：序号 / 药品 / 规格 / 剂量 / 频次 / 疗程 / 来源 / 行号 / 冲突类型 / 严重度 /
依据条款 / 证据摘录 / 复核状态 / 复核人 / 备注。复核状态列在 Excel 里是下拉选项
（已确认 / 需修改 / 不适用），药师逐条勾选后才提交。

## review_table.xlsx 首屏

- 冻结首行 `A2`、autofilter 开、15 列列宽取同一份令牌；
- 三档底色按判定态：命中 `flagged` / 判不出 `undecidable` / 复核无问题 `cleared`；
- 数值列（序号、行号）右对齐，中文按双宽对齐；
- 状态标记用几何字符（● ○ ▲ ▼ ■ □ ▌）配文字标签，不用 emoji、不靠颜色单独表意。

## findings.jsonl 一条

```json
{
  "finding_id": "F-3a1b2c4d5e",
  "issue_type": "cross_org_duplicate",
  "severity": "high",
  "basis_rule_id": "C1",
  "basis_doc": "国卫办医发〔2018〕14号",
  "basis_clause": "第十五条（一）5",
  "basis_text": "《医疗机构处方审核规范》国卫办医发〔2018〕14号 第十五条（一）5",
  "generic_name": "阿莫西林",
  "source_org_codes": ["HOSP-A", "HOSP-B"],
  "evidence_refs": [
    {"source": "外院处方_脱敏样例.xlsx", "line_no": 6, "field": "药品名称", "excerpt": "阿莫西林胶囊"},
    {"source": "本院医嘱导出.csv", "line_no": 2, "field": "药品名称", "excerpt": "阿莫西林胶囊"}
  ],
  "verdict": "flagged",
  "review_status": "待确认",
  "suggestion_draft": "请人工核对是否为重复给药；本条仅为文书提示，不构成诊断或治疗建议。"
}
```

每条 `evidence_refs.excerpt` 都是对应原文行的连续子串，`check_all` 全批自检。

## manifest.json 片段

```json
{
  "package_version": "1.0",
  "ruleset": {"version": "2026.11.18-2", "fingerprint": "...", "rules": ["C1", "C2", "..."]},
  "model": {"calls": 0, "failures": 0, "executed": false, "degraded": true,
            "endpoint_configured": false, "note": "模型端点未配置，本批只跑确定性规则"},
  "routes": [
    {"route": "file_drop", "status": "成功"},
    {"route": "regional_http", "status": "未取到"},
    {"route": "his_view", "status": "未取到"}
  ]
}
```

## 空态 / 错态 / 降级态

- **空态**：外院记录 0 条时，提示「核对表只保留本院医嘱对照列」，不给空白页；
- **错态**：缺环境变量点名缺哪个、文件第几行解析失败；错误是一行可操作的 `Error:`，不吐栈回溯；
- **降级态**：模型端点不可达时导出包头部标注「模型复核未执行」，只跑确定性规则，
  `submit` 直接拒绝写回，须人工逐条复核。

真实运行截图见 `docs/screenshots/`（终端会话与 XLSX 首屏的真实产物）。
