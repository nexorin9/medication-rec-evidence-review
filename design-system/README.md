# design-system · 设计令牌

| 文件 | 角色 | 手改？ |
|------|------|--------|
| `tokens.json` | **令牌真源**：颜色 / 字号 / 间距 / 圆角 / 阴影 / 动效 / 终端语义色 / XLSX 样式 | 是，改这里 |
| `tokens.css` | CSS 变量镜像（给未来任何 Web 渲染面） | 否，由脚本生成 |
| `default/` | 选型工具的**原始输出**（未改写），只作溯源 | 否 |

包内副本 `src/rxrec/render/tokens.json` 与真源逐字节一致（非 editable 安装的兜底），
由 `python scripts/sync_tokens.py` 同步、`--check` 校验。

## 硬约束

* 颜色 / 字号 / 间距 / 圆角 / 时长一律走令牌，源码里不写裸值（例外只有 `0`、`1px`、`100%`）；
* 颜色不单独承载含义——状态必须同时带几何标记与文字标签；
* 禁 emoji 当图标，状态标记只用 `● ○ ▲ ▼ ■ □ ▌`；
* 焦点必须可见（`:focus-visible`），系统要求减少动效时时长归零。

依据 `uis/UI_BASELINE.md`。取值口径与两个渲染面的映射见 `docs/DESIGN.md`。
