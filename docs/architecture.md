# 架构、状态机与审计链

> README 只留速查；本文放分层细节。读者是信息科与内审，按图索骥即可回查每一步。

## 分层与依赖方向

依赖单向向下，业务层只依赖抽象，不碰厂商 SDK：

```
cli/main.py              命令入口 + 最外层一次错误翻译
   │
   ├─ adapters/           三路取数 → 统一 MedicationEntry（A 接口 / B 视图 / C 文件）
   ├─ engine/             装配引擎：路由 → 压密 → 估测 → 门限 → 留底/取回
   ├─ normalize/          表述归一：结构/schema → 剂量频次 → 字典 → 歧义与冲突
   ├─ rules/              规则表（依据 + 文号 + 条款）+ 确定性判定内核
   ├─ findings/           行号级证据链（excerpt ⊂ 原文行）+ Finding 结构
   ├─ gateway/            单一 ModelGateway（OpenAI 兼容）+ 提示词/schema 契约
   ├─ store/              双状态机 + 幂等批次台账 + 原文留底库（SQLite）
   ├─ writeback/          出站写回客户端 + 退避队列 + 提交前校验
   └─ export/             七件套落盘 + 脱敏自检 + 可复现归档
```

业务层（rules / normalize / cli）**只调用** `gateway.ModelGateway`，不 import 任何厂商 SDK；
换 provider 只改 `MODEL_*` 环境变量，不改业务代码。

## 关键不变量

1. **行数守恒**：物理行 = 解析行 + 非用药行；对不上即 `RowConservationError` 中止。
2. **摘录即原文**：`evidence_refs.excerpt` 必须是原文行的连续子串；`check_all` 全批扫描。
3. **合并单元格按锚点**：回填值记锚点行，证据行号指向锚点行，摘录仍出自那个物理行。
4. **三路逐字段相等**：A/B/C 三路取同一份内容，产出结构逐字段相等（conformance）。
5. **判不了不等于没问题**：无授权知识库的项目一律 `undecidable`，不降级为 `cleared`。
6. **状态只由人推进**：复核状态只经药师勾选；模型与工具永不自动确认、永不自动写回。
7. **幂等**：`sha256(patient_ref|batch_ref)`；同批重放不产生第二份复核单。
8. **失败不静默**：异常消息与载荷不入日志（只留栈帧与异常类型）；模型不可达显式标注并禁写回。

## 双状态机

### Finding 判定态（引擎给出，四态）

```
flagged ──药师勾选──► cleared（复核无问题）
   │                     ▲
   ├──判不出──► undecidable（人工判断）──人工确认──┘
   └──规则不适用──► out_of_scope
```

判定态决定审查表底色档位；复核状态是药师手填的那一格，两条轴分开。

### 复核单态（药师推进，六态）

```
draft → pending_review → submitted → returned → resubmitted → closed
                             │           ▲            │
                             └─ 补料说明 ─┘            └─ 收件确认 ─► closed
```

- `submitted` 前置：有勾选记录 + 复核人非空；
- `returned → resubmitted` 前置：有补料说明；
- `closed` 前置：有收件确认；
- 非法跃迁直接报错，不回退、不静默改状态；每次跃迁落一条审计。

## 审计链

一条判定一行审计，`audit.jsonl` 字段：

| 字段 | 来源 |
|---|---|
| `finding_id` | `make_finding_id(rule_id, 定位要素)` 稳定 ID |
| `basis_rule_id` / `basis_doc` / `basis_clause` / `basis_excerpt` | 规则表 |
| `evidence_refs[{source,line_no,field,excerpt}]` | 行号级证据链 |
| `model_call_id` | ModelGateway 调用元数据（无调用则空并标未执行） |
| `reviewer` | 药师勾选时的复核人 |
| `timestamp` | 跃迁时刻 |

审计条目数与 findings 条数一一对齐（测试断言）。写回成功后 `receipt_no` 与提交时间回写进审计。

## 装配引擎与源仓机制对照

| 源仓机制 | 代码证据 | 本产品落地 |
|---|---|---|
| 内容类型分派 | `crates/headroom-core/src/transforms/pipeline/mod.rs` | `engine/router.py` 五形态路由 |
| 无损压密 | 同上 `ReformatTransform` | `engine/reformat.py` 字段集守恒 |
| 冗余门限 | `.../pipeline/offloads/mod.rs` | `engine/bloat.py` 五类估测 + `threshold.py` 三分支 |
| 并行编排 | `.../pipeline/orchestrator.rs` | `engine/pipeline.py` 线程池 + 三元组 |
| 留底/取回 | `.../ccr/mod.rs` | `store/origins.py` SHA-256 键 + TTL + `engine/retrieve.py` |
| 失败纪律 | `headroom/transforms/pipeline.py:35-47` | `engine/errors.py` 失败即中止 |
| CLI 错误翻译 | `headroom/cli/main.py:10-36` | `cli/main.py` 最外层一次翻译 |
| 准确率门禁 | `headroom/evals/__main__.py:39-41` | `verify.py` 五数门禁 |
| 夹具对拍 | `headroom-parity/src/lib.rs:15-56` | `test_adapters_conformance.py` Match/Diff/Skipped |

改栈说明：执行环境无 Rust 工具链（`cargo`/`rustc` 缺失），核心引擎改以 Python 实现，
产品能力、数据模型、验收口径与交付形态不变；目录命名与职责划分与源仓一一对应，
移植回 Rust 时算法契约测试与 conformance 测试可双跑。
