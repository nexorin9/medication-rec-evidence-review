# 设计令牌与渲染口径

> 本文件是**设计与实现口径**，不是使用说明（使用说明看 `README.md`）。
> 硬约束：`uis/UI_BASELINE.md`；冲突时以基线为准。

## 0. 一句话

本产品只有两个渲染面：**终端摘要**（跑批时看）与 **XLSX 审查表**（药师在 Excel 里逐条勾选）。
两个面读**同一份** `design-system/tokens.json`——药师在终端看到的红，和表里那一行的底色，
必须是同一个红。两边各写一套颜色，是这类产品最常见也最招人烦的坑。

## 1. 令牌真源与派生关系

```
design-system/tokens.json          ← 人改的真源（唯一手改的令牌文件）
        │
        ├── scripts/sync_tokens.py ──► src/rxrec/render/tokens.json   （包内副本，给非 editable 安装）
        │                          └─► design-system/tokens.css      （CSS 变量镜像）
        │
        └── rxrec.render.tokens     ← 终端渲染面读它
            rxrec.export.xlsx_style ← XLSX 渲染面读它（同一份）
```

| 产物 | 谁用 | 漂移怎么被发现 |
|------|------|----------------|
| `design-system/tokens.json` | 人改 | — |
| `src/rxrec/render/tokens.json` | 非 editable 安装时的兜底 | `tests/test_tokens.py` 逐字节比对 |
| `design-system/tokens.css` | 未来任何 Web 渲染面 | `tests/test_tokens.py` 重新生成后比对 |

改完令牌后跑一次：

```bash
python scripts/sync_tokens.py          # 写两份产物
python scripts/sync_tokens.py --check  # 只检查，不一致即非零退出
```

`design-system/default/` 是选型工具的**原始输出**（未改写），留作溯源，不是运行时真源。

## 2. 令牌表

### 2.1 品牌色与中性色

| 令牌 | 值 | 用途 |
|------|-----|------|
| `--color-primary` | `#0B6E99` | 主色：表头、主操作、焦点环（只用于一处主操作，不铺大面积底色） |
| `--color-primary-dark` | `#07506F` | 主色按下态 |
| `--color-primary-light` | `#E3F0F7` | 主色浅底（选中行、区块底） |
| `--color-on-primary` | `#FFFFFF` | 主色上的文字（对比度 5.7:1） |
| `--color-page` | `#F7F8F8` | 页面背景（比纯白柔和，长时间看不刺眼） |
| `--color-surface` | `#FFFFFF` | 卡片 / 表体背景 |
| `--color-border` | `#E3E7EA` | 分隔线（1px hairline） |
| `--color-text` | `#1A1F24` | 主文字（不用纯黑） |
| `--color-text-muted` | `#5B6670` | 次要文字：说明、时间、来源 |
| `--color-text-placeholder` | `#98A2AC` | 占位与禁用文字 |
| `--color-disabled-bg` | `#EFF2F4` | 禁用态底色 |

### 2.2 语义四色

| 令牌 | 值 | 语义 | 本产品里的场景 |
|------|-----|------|----------------|
| `--color-danger` | `#B42318` | 违规 / 失败 / 必须处理 | 命中（重复给药、剂量冲突、编码不合规） |
| `--color-warning` | `#B54708` | 待确认 / 临界 | 判不出（依据不足，须人工判断） |
| `--color-success` | `#067647` | 通过 / 已闭环 | 已复核无问题 |
| `--color-info` | `#175CD3` | 提示 / 说明 | 来源说明、进度提示、悬停说明 |

语义色**不得挪作装饰**，也不得用颜色单独承载含义——状态必须同时带几何标记与文字标签。

### 2.3 字体、间距、圆角、动效

| 组 | 令牌 | 值 |
|----|------|-----|
| 字体栈 | `--font-sans` | `-apple-system, BlinkMacSystemFont, "PingFang SC", "HarmonyOS Sans SC", "Source Han Sans SC", "Microsoft YaHei", system-ui, sans-serif` |
| 字体栈 | `--font-mono` | `ui-monospace, "SF Mono", Menlo, Consolas, monospace` |
| 字号阶梯 | `--text-2xs` … `--text-3xl` | 11 / 12 / 13 / 14 / 16 / 20 / 26 / 32 px（CSS 镜像里写 rem） |
| 字重 | `--weight-regular/medium/semibold` | 400 / 500 / 600（中文里 700 以上会糊，不用） |
| 行高 | `--line-height-heading/body/table/metric` | 1.25 / 1.5 / 1.35 / 1.1 |
| 数字对齐 | `--font-numeric` | `tabular-nums`（数值列必须等宽，否则数字跳字） |
| 间距 | `--space-1` … `--space-10` | 4 / 8 / 12 / 16 / 20 / 24 / 32 / 40 px（4 为基数，8 为主格） |
| 圆角 | `--radius-sm/md/lg/pill` | 4 / 6 / 8 / 999 px |
| 阴影 | `--shadow-sm/md/lg` | 三级浮层 |
| 动效 | `--dur-1/2/3/4` | 120 / 180 / 240 / 320 ms（按钮 / 悬停 / 面板 / 视图过渡） |
| 缓动 | `--ease-enter/exit/move` | `cubic-bezier(.2,.8,.2,1)` / `cubic-bezier(.4,0,1,1)` / `ease-in-out` |
| 表格行高 | `--table-header-h` / `--table-row-h` | 40px / 36px（紧凑 32px，可点击行 44px） |

## 3. 两个渲染面的取值口径

### 3.1 终端摘要面

| 维度 | 口径 |
|------|------|
| 字体 | 系统等宽；无字体栈概念（终端由用户机器决定） |
| 列宽 | 取 `xlsx.column_width` 的同一份列宽值，终端与表格对同一列给同样的宽度 |
| 宽度计算 | 中文按两倍宽计算（`unicodedata.east_asian_width`），全角字符不会把表格挤歪 |
| 对齐 | `序号` / `行号` 右对齐，其余左对齐 |
| 颜色 | ANSI SGR（256 色基本色），令牌里 `terminal.semantic.*.ansi` 给序列 |
| 出色开关 | 非 TTY（重定向、CI、非交互 shell）自动关色；`NO_COLOR` 环境变量同样关色 |
| 底色 | 终端不铺底色（会脏），只靠前景色 + 几何标记 |

### 3.2 XLSX 审查表面

| 维度 | 口径 |
|------|------|
| 列序 | 固定 15 列，与 `rxrec.export.review_table.REVIEW_TABLE_COLUMNS` 同源，**每批不许变**（药师每周看同一张表） |
| 表头 | 底色 `--color-primary`，白字加粗，居中，行高 24 |
| 三档底色 | `flagged` `#FBE9E7`（命中待处理）/ `undecidable` `#FDF0E2`（判不出待人工判断）/ `cleared` `#E8F5EE`（复核无问题） |
| 判不出 ≠ 已通过 | 两档底色必须不同；**判不出永远不落 cleared 档** |
| 字号 | 表体 10pt、表头 11pt、脚注 9pt（令牌 `xlsx.font.*_size`） |
| 行高 | 表体 22pt、脚注 18pt |
| 冻结 | 冻结首行（`A2`），药师横向滚列时表头不跑 |
| 筛选 | 首行开 autofilter |
| 字体名 | `Microsoft YaHei`（院内 Windows 机器必有；不引需要联网加载的中文字体） |
| 数值列 | 右对齐 + `tabular-nums` 等宽 |

### 3.3 两个面的同源约束

* 三档底色与终端语义色**同名**：`hit ↔ flagged`、`undecidable ↔ undecidable`、`cleared ↔ cleared`；
* 终端语义色 `terminal.semantic.*.hex` 与 XLSX 底色**同一族色**（同一次改动会一起变）；
* 任何一方改了颜色，另一方不用改——因为读的是同一份 JSON。

## 4. 状态标记约定（禁 emoji）

状态标记只用**几何字符**，不用 emoji、不用图片、不用 Unicode 图标字体。
emoji 当图标是「一眼像 demo」的最强信号，机器也扫得出来。

| 标记 | 字符 | 含义 | 终端用法 | XLSX 用法 |
|------|------|------|----------|-----------|
| 命中 | `●` | 判定命中，待药师处理 | 行首前缀 + danger 色 | `flagged` 档底色 |
| 判不出 | `▲` | 依据不足 / 表述判不出 | 行首前缀 + warning 色 | `undecidable` 档底色 |
| 已通过 | `○` | 复核无问题 | 行首前缀 + success 色 | `cleared` 档底色 |
| 错误 | `■` | 解析失败 / 缺字段 / 行数对不上 | 错态行 + error 色 | 错态说明行 |
| 不可用 | `□` | 某一路取数不可用 / 该规则未执行 | 来源状态行 | 灰置行 |
| 加载中 | `▌` | 跑批进度 | 进度行（超过 2s 必须给进度） | —（跑批在终端侧） |
| 焦点 | `▼` | 当前行 / 当前聚焦项 | 焦点行 + focus 色 | 选中行 |

硬约束：

1. 标记**必须与文字标签同时出现**（如 `● 命中`），颜色与标记都只是辅助；
2. 允许集只有 `● ○ ▲ ▼ ■ □ ▌`，新增标记要改令牌并改测试；
3. `tests/test_tokens.py` 会扫描 `src/`、`README.md`、本文件，检出 emoji 即失败。

## 5. 七态

核查类产品的真实使用场景是「数据脏、网络抖、用户点错」，只做默认态等于只做了演示。
两个渲染面都要有这七态：

| 态 | 终端摘要面 | XLSX 审查表面 |
|----|------------|----------------|
| 默认 | 普通数据行 | 普通数据行 |
| 禁用 | 灰置行（不可勾选 / 不可编辑） | `disabled` 底色行 |
| 加载 | 进度行 `▌ 正在解析材料…` | —（跑批在终端侧） |
| 空 | 空态提示 + 下一步动作 | 空态说明行 |
| 错 | 错态行（缺哪个环境变量 / 哪个文件第几行解析失败） | 错态说明行 |
| 焦点 | 焦点行（键盘可达、焦点可见） | 选中行 |
| 悬停说明 | 脚注说明行（解释列口径） | 脚注行 |

空态与错态必须给**可执行的下一步**，不给空白页、不给一句「出错了」。

## 6. 焦点与降级

| 项 | 口径 |
|----|------|
| 焦点可见 | `:focus-visible { outline: 2px solid var(--ring); outline-offset: 2px; }`；**禁止** `outline: none` 了事 |
| 焦点环颜色 | `--ring` = `--color-primary`，与相邻色对比度 ≥ 3:1 |
| 动效降级 | `@media (prefers-reduced-motion: reduce)` 把 `--dur-1/2/3/4` 全部归零 |
| 终端降级 | 非 TTY 自动关色；色板缺失时按「无可用样式」处理，不抛错 |
| 表格降级 | 底色与标记同时表达状态；打印或黑白复印时靠标记仍能分辨 |
| 动效上限 | 只在按钮按下（位移 1px）、面板进出、视图切换三处用动效，其余保持静态 |
| 动效幅度 | 位移不超过 24px，且必须配透明度变化 |

## 7. 验收

```bash
python3 -m pytest tests/test_tokens.py -q    # 令牌断言（含裸色值 / 裸字号 / emoji 扫描）
python scripts/sync_tokens.py --check        # 三份令牌产物一致
python3 ../cf_ui_ref.py --audit .            # UI 机检：error 必须为 0
```

机检里若只剩 `NO_VISUAL_EVIDENCE`（截图不足）一条 warn，属正常：真实运行截图在
采集截图任务里补，补完前截图目录为空是**过程态**，不是交付态。
