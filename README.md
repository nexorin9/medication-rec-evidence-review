# 跨机构用药重整依据审查系统

> 药师把外院处方导出件与本院医嘱放进一个投递目录，跑一条命令拿到《跨机构用药重整审查表》：
> 每条问题写明冲突类型、用药审核依据条款（文件 + 文号 + 条款）与原文行号，药师逐条勾选后一次提交药学工作站。

本系统只做**文书草稿、结构整理、缺项与依据提示**：每条结论都必须人工复核，
不输出诊断或治疗建议，不改医嘱，不代签。

## 适用场景 / 目标岗位

| 岗位 | 什么时候用 | 得到什么 |
|------|------------|----------|
| 药学部临床药师 | 转院患者带外院处方进来，开本院医嘱前把两边用药逐条核一遍 | 一张按行排好的审查表：哪两条药重复、依据哪条、分别出自哪份材料第几行 |
| 临床科室医师 | 药师提交复核单后据此核对本院医嘱 | 复核单里每条结论的原文出处，点开即可比对 |
| 药学信息岗 | 月度审核追溯、内审与药事会抽查 | 一份可复现导出包：判定集、原文留底、审计流水、依据版本号 |
| 住院医师 | 接收重整意见后开立或调整本院医嘱 | 每条待核对的用药冲突及其官方依据条款，便于与药师对账 |

## 能力要点

- **结论自带出处**：每条问题带文件名、物理行号与原文摘录，摘录必须是原文行的连续子串——点回原文对得上，才算有出处。
- **外院格式再乱也不丢行**：多行表头、合并单元格、空行、分页分隔行、重复表头、GB18030 生僻字、超长字段都能解析；行数对不上就报错中止。
- **依据钉在官方条款上**：每条判定写明依据文件、文号与条款，并保留条款原文；判不了的明说判不了，不拿「没问题」充数。
- **三路取数逐字段相等**：区域平台调阅、本院 HIS 只读视图、外院文件投递产出同一个内部结构，可对拍。
- **表述归一与确定性判定分层**：自由表述先归一成结构，再跑量限、计数、编码结构、字典映射、成分交集等确定性算子；相互作用、适应证、配伍禁忌一律判不出交药师人工审。
- **产出是能带走的表**：导出包含 UTF-8 带 BOM 的审查表 CSV（Excel 双击不乱码）、XLSX、机器可读判定集与原文留底。
- **模型只做规则做不了的部分**：不可达时降级为纯规则判定并在导出包头部标注「模型复核未执行」，且禁止写回。

## 快速开始

### 依赖与安装

- Python ≥ 3.10；仅纯 Python 包，无外网依赖、无容器、无 systemd。
- 依赖见 `requirements.txt`：click / requests / openpyxl / jsonschema / pydantic / rich / pytest。

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
rxrec --help
```

### 配置

跑批取数只依赖投递目录文件，**不需要**任何凭据；接区域平台、药学工作站、模型端点时才需要环境变量。
凭据一律从环境变量读，缺任一必需项明确报错并指出缺哪一个，不静默退回本地样例。

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `REGIONAL_RECORD_BASE_URL` | 无 | 区域平台调阅接口根地址（读） |
| `REGIONAL_RECORD_TOKEN` | 无 | 区域平台调阅 Bearer 令牌（读） |
| `HIS_DB_DSN` / `HIS_DB_USER` / `HIS_DB_PASSWORD` | 无 | 本院 HIS 只读视图连接串与账号（读） |
| `PHARMACY_BASE_URL` | 无 | 药学工作站接口根地址（写） |
| `PHARMACY_TOKEN` | 无 | 药学工作站 Bearer 令牌（写） |
| `MODEL_BASE_URL` / `MODEL_API_KEY` / `MODEL_NAME` | 无 | 院内模型端点（OpenAI 兼容面）与密钥、模型名 |
| `MODEL_TIMEOUT_SECONDS` | `60` | 模型调用超时秒数 |
| `MODEL_MAX_RETRIES` | `2` | 模型调用最大重试次数 |
| `RXREC_BLOAT_THRESHOLD` | `0.30` | 冗余门限：估测值高于等于即留底、低于即跳过 |
| `RXREC_OFFLOAD_FALLBACK_RATIO` | `1.00` | 估测器异常降级时的保守留底比例 |
| `RXREC_WORKERS` | CPU 核数一半（最少 1） | 并行压密/估测线程数 |
| `RXREC_DOSE_CONFLICT_RATIO` | `0.20` | C2 跨机构剂量冲突阈值内候选比例 |
| 投递目录 `_inbox_meta.json` | 无 | 批次元信息：`patient_ref` / `batch_ref` 与各文件机构编码、来源类型 |

### 构建与验证

```bash
pytest tests/ -q                                    # 全量测试（406 passed）
rxrec verify                                         # 标注集五数门禁，低于阈值非零退出
rxrec assemble --inbox tests/samples/inbox --out out # 跑一次真实批处理
rxrec doctor                                         # 自检 12 个环境变量与依赖
bash scripts/verify_install.sh                       # 可重复安装验证（任一步失败即非零退出）
```

### 主命令速查

| 命令 | 用途 |
|------|------|
| `rxrec assemble --inbox <dir> --out <dir> [--patient-ref] [--batch-ref] [--progress]` | 跑批出导出包 |
| `rxrec verify [--gold tests/gold] [--strict]` | 标注集门禁 |
| `rxrec submit --package <dir> [--resume]` | 提交勾选后的复核单（降级态拒绝） |
| `rxrec fetch --patient-ref <id> [--from <date>]` | 按假名调阅区域平台用药记录 |
| `rxrec lookup --marker <marker>` | 按 `<<origin:HASH>>` 标记取回原文 |
| `rxrec doctor` | 逐项点名环境变量与依赖自检 |

## 典型场景

### 场景 1：药学部药师 —— 转院患者带外院处方来开本院医嘱

把外院带药单与本院医嘱放进投递目录，跑一次批处理拿审查表；表里每条重复给药都带两边行号，
逐条在 Excel 下拉勾选复核状态后提交。等价 CLI：`rxrec assemble --inbox <dir> --out out`。

### 场景 2：临床科室医师 —— 据此核对本院医嘱

打开导出包里的 review_table.xlsx，按「证据摘录」与「行号」回到原文比对；
等价 CLI：`rxrec lookup --marker '<origin:HASH>'` 取回原文行。

### 场景 3：药学信息岗 —— 内审追溯与药事会抽查

按批次号或患者假名反查台账，核对依据版本号与审计流水；等价 CLI：`rxrec verify`。

### 场景 4：模型端点维护时 —— 降级跑批

端点不可达时只跑确定性规则，导出包头部标注「模型复核未执行」，`submit` 直接拒绝写回；
模型恢复后按同一幂等键重跑，不产生第二份复核单。

### 场景 5：断网或工作站维护时 —— 写回失败续跑

写回超时进指数退避队列并标 `pending_writeback`；`rxrec submit --package <dir> --resume` 从队列续跑，不丢不重。

### 场景 6：凭证核查前 —— 自检环境

`rxrec doctor` 逐项列出 12 个环境变量到位情况，缺哪个点名哪个；模型端点未配提示将以降级模式运行。

## 输出样例

真实脱敏片段见 `docs/examples.md`。审查表固定 15 列：序号 / 药品 / 规格 / 剂量 / 频次 / 疗程 /
来源 / 行号 / 冲突类型 / 严重度 / 依据条款 / 证据摘录 / 复核状态 / 复核人 / 备注。

```csv
序号,药品,规格,剂量,频次,疗程,来源,行号,冲突类型,严重度,依据条款,证据摘录,复核状态,复核人,备注
1,阿莫西林胶囊,0.25g,0.5g,qd,7天,EXT-037 + LOCAL,外院处方.xlsx:6；本院医嘱.csv:2,cross_org_duplicate,high,《医疗机构处方审核规范》国卫办医发〔2018〕14号 第十五条（一）5,阿莫西林胶囊,待确认,,请人工核对是否重复给药
```

导出包 `out/<patient_ref>-<batch_ref>/` 七件套：`review_table.csv` / `review_table.xlsx` /
`findings.jsonl` / `evidence_index.json` / `origins/` / `audit.jsonl` / `manifest.json`。

## 概念 / 实测对照

`docs/concepts/visual-target.md` 是视觉目标卡（终端摘要 + XLSX 审查表两处渲染面，三态）。
`docs/screenshots/` 是**真实运行截图**：满数据 `01-assemble-full.png`、空态 `02-assemble-empty.png`、
错态 `03-assemble-error.png`、`doctor` 降级提示 `04-doctor.png`、XLSX 首屏 `05-xlsx-review-table.png`。

> 诚实标注：概念侧是设计意图，截图侧是真实产物，两者必有差距——目标里的配色与字号阶梯
> 到实测里受终端与 Excel 渲染限制。本 README 不放「事后效果图」抹平这个差距。

![跑批摘要实测](docs/screenshots/01-assemble-full.png)

![XLSX 审查表实测](docs/screenshots/05-xlsx-review-table.png)

## 架构与数据流

```
投递目录 / 三路取数
  外院处方 xlsx / 本院医嘱 csv / 区域平台 GET / HIS 只读视图
        │ 编码探测 → 表头识别 → 逐行归类 → MedicationEntry
        ▼
装配引擎  路由(五形态) → 无损压密(字段集守恒) → 五类冗余估测
        │ → 门限决策(留底/跳过/截断) → SQLite 留底(SHA-256+TTL) / 按需取回
        ▼
表述归一  结构/schema → 剂量单位频次疗程 → 通用名→医保编码字典 → 歧义拒绝与 C2 冲突候选
        ▼
确定性判定内核 + 规则表（依据文件 + 文号 + 条款 + 算子）
        ▼
行号级证据链 evidence_refs{source,line_no,field,excerpt} + excerpt ⊂ 原文行自检
        ▼
导出包七件套（落盘前脱敏自检，命中即报错且不留包）
        ▼  药师在 Excel 下拉勾选复核状态
提交前校验（只发勾选项、降级态禁写回）→ POST 药学工作站（幂等键）→ 回执号回写台账与审计
```

### 关键不变量

- **行数守恒**：物理行 = 解析行 + 非用药行，对不上即中止；合并单元格按锚点行定位。
- **摘录即原文**：证据摘录是原文行连续子串，全批自检；跨行、改写一律判失败。
- **三路逐字段相等**：同一内容走 A/B/C 三路产出同结构，差异报出哪路哪个字段不等。
- **判不了不等于没问题**：无授权知识库的项目一律 undecidable，不降级为 cleared。
- **状态只由人推进**：复核状态只经药师勾选；模型输出永不自动确认、永不自动写回。
- **幂等与不丢不重**：`sha256(patient_ref|batch_ref)`，写回失败进退避队列，同批重放不产生第二份单。
- **失败不静默**：异常消息与载荷不入日志；模型不可达显式标注并禁写回。

## 安全与合规边界

- 只做文书草稿、结构整理、缺项与依据提示，每条判定挂依据条款、必须人工复核；不输出诊断或治疗建议，不代签。
- 全程只用假名 `patient_ref`；导出包与原文留底不落姓名、证件号、住院号、真实处方号；落盘前正则自检，命中即删包。
- 相互作用、适应证、配伍禁忌不得由模型凭记忆生成——必须来自授权知识库，无知识库一律判不出。
- 凭据只从环境变量读，缺任一必需项明确报错并指出缺哪一个；默认路径不指向本地替身。

## 验收与自检

| 验收项 | 命令 | 期望结果 |
|--------|------|----------|
| 全量测试 | `pytest tests/ -q` | 406 passed |
| 标注集门禁 | `rxrec verify` | 五数达标，precision/recall/依据正确率 ≥0.90/0.85/0.90，拒判率与证据定位率 1.00 |
| 竖切与行数守恒 | `pytest tests/test_vertical_slice.py -q` | 外院 10 行 = 6 解析 + 4 非用药，判定带 C1 依据与两处行号 |
| 三路对拍 | `pytest tests/test_adapters_conformance.py -q` | 同一内容三路逐字段相等 |
| 状态机与幂等 | `pytest tests/test_state_machine.py tests/test_idempotency.py -q` | 非法跃迁报错、同批重放一份单 |
| 导出包七件套 | `pytest tests/test_export_package.py -q` | 六文件 + 原文留底，审计对齐、脱敏拦截、可复现 |
| 实测截图 | `ls docs/screenshots/*.png \| wc -l` | ≥2 张真实运行截图 |
| UI 体检 | `python3 ../cf_ui_ref.py --audit .` | 0 error |
| 令牌同源 | `python scripts/sync_tokens.py --check` | 令牌、包内副本、CSS 镜像一致 |

## 项目结构

```text
medication-rec-evidence-review/
├── README.md / LICENSE / pyproject.toml / requirements.txt / qrcode.jpg
├── design-system/          # 令牌真源、CSS 镜像、选型留档
├── docs/                   # DESIGN / cli / examples / architecture / concepts / screenshots
├── scripts/                # make_sample_inbox / gen_dataset / sync_tokens / compare_packages
│                           # run_benchmark / capture_screenshots / verify_install
├── src/rxrec/
│   ├── config.py / verify.py / cli/ / render/
│   ├── engine/             # router / reformat / bloat / threshold / pipeline / retrieve / errors
│   ├── adapters/           # base / file_drop / regional_http / his_view / conformance / degrade
│   ├── normalize/          # schema / expressions / drug_dict / ambiguity / regression / data
│   ├── rules/              # table（依据条款）/ engine（确定性算子）
│   ├── findings/           # model / evidence（行号级证据链）
│   ├── gateway/            # model（单一网关）/ prompts / degrade
│   ├── store/              # state / batches / origins
│   ├── writeback/          # pharmacy / queue / guard
│   └── export/             # seven-piece 包 / 脱敏自检 / 可复现 / 版式令牌
└── tests/
    ├── gold/               # 60 例人工标注夹具（36 负样本 + 10 官方种子）
    ├── stress/             # 生成器压力集（只做吞吐，不声称准确率）
    ├── samples/            # 三形态边界样例 + 真实形态投递目录
    └── test_*.py           # 41 个测试文件（406 用例）
```

完整 CLI 参数与配置见 `docs/cli.md`，输出样例见 `docs/examples.md`，架构与状态机见 `docs/architecture.md`。

## License

MIT

## 关注我们

欢迎扫码关注公众号，获取项目更新与交流加群：

![关注我们](qrcode.jpg)

---

## 关注我们

欢迎扫码关注公众号，获取项目更新与交流加群：

![关注我们](qrcode.jpg)