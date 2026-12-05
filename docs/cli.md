# 命令行参考与配置契约

> 本文是「代码常量 ↔ 文档」的**单一契约**：所有参数默认值、环境变量、协议字段以本文为准，
> 代码里的常量须与本文逐项对齐。README 只保留速查表，完整参考在这里。

## 环境变量（12 项，凭据只从环境变量读）

| 变量 | 用途 | 默认值 | 缺失时行为 |
|---|---|---|---|
| `REGIONAL_RECORD_BASE_URL` | 区域平台调阅接口基址 | 无 | 该路标「凭据缺失·不可用」，其余路继续 |
| `REGIONAL_RECORD_TOKEN` | 区域平台调阅 Bearer 令牌 | 无 | 同上 |
| `HIS_DB_DSN` | 本院 HIS 只读库连接串 | 无 | 该路标「凭据缺失·不可用」 |
| `HIS_DB_USER` | HIS 只读账号 | 无 | 同上 |
| `HIS_DB_PASSWORD` | HIS 只读账号口令 | 无 | 同上 |
| `PHARMACY_BASE_URL` | 药学工作站复核单接口基址 | 无 | `submit` 直接报错并点名，绝不退回本地替身 |
| `PHARMACY_TOKEN` | 药学工作站 Bearer 令牌 | 无 | `submit` 直接报错并点名 |
| `MODEL_BASE_URL` | 院内模型端点（OpenAI 兼容） | 无 | 模型复核未执行，降级态仅规则判定，禁写回 |
| `MODEL_API_KEY` | 模型端点密钥 | 无 | 同上 |
| `MODEL_NAME` | 模型名 | 无 | 同上 |
| `MODEL_TIMEOUT_SECONDS` | 单次模型调用超时（秒） | `60` | 取默认值 |
| `MODEL_MAX_RETRIES` | 模型调用最大重试次数 | `2` | 取默认值 |

## 装配引擎门限（环境变量，可配）

| 变量 | 用途 | 默认值 |
|---|---|---|
| `RXREC_BLOAT_THRESHOLD` | 冗余度门限（0–1），高于等于即留底、低于即跳过 | `0.30` |
| `RXREC_OFFLOAD_FALLBACK_RATIO` | 估测器异常降级时的保守留底比例 | `1.00` |
| `RXREC_WORKERS` | 并行压密/估测线程数 | CPU 核数的一半（最少 1） |
| `RXREC_DOSE_CONFLICT_RATIO` | C2 跨机构剂量冲突「阈值内候选」比例 | `0.20` |

门限边界规则：估测值**等于**门限走「留底」一侧（保守），等于 0 且样本量足走「跳过」。

## 幂等键算法

- 计算：`sha256(patient_ref + "|" + batch_ref)`，六十四位小写十六进制。
- 分隔符固定为单个 ASCII 竖线 `|`，与请求头 `Idempotency-Key` 同值。
- 防粘连：拼接前若某一段本身含 `|`，先把它转义成 `%7C`，保证拼接串里只有中间那一个分隔符——
  这样 `("A|B", "C")` 与 `("A", "B|C")` 得到不同的键。普通的假名与批次号不含竖线，
  键仍严格等于上面的公式。
- 同一幂等键、同一载荷指纹 → 返回同一回执号，不产生第二份复核单。
- 同一幂等键、不同载荷指纹 → 拒绝并报错，不覆盖既有复核单。

## 对外协议

### 读：区域平台调阅

- `GET {REGIONAL_RECORD_BASE_URL}/api/v1/regional-medication-records?patient_ref=<假名>&from=<批次日>`
- `Authorization: Bearer $REGIONAL_RECORD_TOKEN`
- 13 字段映射：`drug_code / drug_name / generic_name / spec / strength / dose_value / dose_unit / freq_code / route / start_date / days / source_org_code / raw_text`
- 失败：401/403→认证失败；404→无记录；5xx/超时→退避重试 ≤2 次后标该来源不可用；未知字段进 `unmapped_fields`。

### 读：本院 HIS 只读视图

- 视图：`v_medication_order`、`v_allergy_history`
- 凭据：`HIS_DB_DSN / HIS_DB_USER / HIS_DB_PASSWORD`
- SQL 只含 `SELECT`；连接串或账号带写权限迹象即拒绝执行。
- 过敏史自由文本原样保留 `raw_text`，交归一层，不在适配层猜结构。

### 写：药学工作站复核单

- `POST {PHARMACY_BASE_URL}/api/v1/medication-reconciliation-reviews`
- `Authorization: Bearer $PHARMACY_TOKEN`
- `Idempotency-Key: sha256(patient_ref|batch_ref)`
- body 字段规范（常量 `WRITEBACK_BODY_FIELDS`）：

```json
{
  "patient_ref": "PX-...",
  "batch_ref": "B-...",
  "findings": [
    {
      "drug_code": "...",
      "issue_type": "...",
      "severity": "...",
      "basis_rule_id": "...",
      "evidence_refs": [{"source": "...", "line_no": 3, "field": "...", "excerpt": "..."}],
      "review_status": "已确认|需修改|不适用",
      "suggestion_draft": "..."
    }
  ]
}
```

- `review_status` 取值域固定：`已确认` / `需修改` / `不适用`；只发药师勾选项。
- 回执必需字段：`receipt_no` / `receipt_status` / `server_time`；缺字段即判失败，不吞。
- 失败分类：业务错误码→不重试并回报；超时→进退避重试队列；部分成功→已收条目不再重发、未收条目留队列；幂等重投→同一回执号。
- 降级态（模型复核未执行）禁止写回。

## 六子命令

| 命令 | 作用 |
|---|---|
| `rxrec assemble --inbox <dir> --out <dir> [--patient-ref] [--batch-ref] [--progress]` | 跑批出导出包 |
| `rxrec verify [--gold tests/gold] [--strict]` | 标注集门禁，低于阈值非零退出 |
| `rxrec submit --package <dir> [--resume]` | 提交勾选后的复核单 |
| `rxrec fetch --patient-ref <id> [--from <date>]` | 按 patient_ref 调阅区域平台用药记录 |
| `rxrec lookup --marker <marker>` | 按 `<<origin:HASH>>` 标记取回原文 |
| `rxrec doctor` | 自检环境变量与依赖，逐项点名 12 项 |

最外层错误翻译一次：缺环境变量、文件第几行解析失败、来源不可用、模型不可达，各翻成一行可操作的 `Error:` 文案，退出码非零。
