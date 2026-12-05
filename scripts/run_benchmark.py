#!/usr/bin/env python3
"""人工基线对照与惊艳点测量（task 43）。

产出 ``reports/benchmark.md``：旧做法四步的人工基线（约 40 分钟/例，明确标
「经验推断·待现场标定」）与本产品**实测**耗时并列。实测在同一份样例、同一台
机器上进行；分层计时把解析 / 压密 / 归一 / 规则判定 / 导出各段拆开，模型调用
单列。人工复核那一段（随机抽 20 条按结论回原文核对）不可省，如实写明口径。

40 分钟绝不写成实测值——那是没有现场标定的经验推断。
"""

from __future__ import annotations

import json
import platform
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
INBOX = PROJECT_ROOT / "tests" / "samples" / "inbox"
REPORT = PROJECT_ROOT / "reports" / "benchmark.md"

#: 旧做法四步的人工基线（经验推断，待现场标定）
MANUAL_BASELINE_MINUTES = 40
MANUAL_STEPS = (
    "抄外院条目",
    "找通用名",
    "翻规范找依据",
    "手写复核单",
)
#: 抽查口径：随机抽 20 条按结论回原文核对（人工复核本身不可省）
SPOT_CHECK_COUNT = 20


def _timed(label: str, fn):
    started = time.perf_counter()
    result = fn()
    return result, time.perf_counter() - started


def measure() -> dict[str, object]:
    """在同一份样例上实测各段耗时。"""
    from rxrec.adapters.file_drop import FileDropAdapter, InboxMeta
    from rxrec.engine.reformat import reformat
    from rxrec.rules.engine import evaluate_findings

    meta = InboxMeta.load(INBOX)
    batch, t_parse = _timed("解析", lambda: FileDropAdapter(INBOX, meta).fetch())

    def do_reformat():
        for entry in batch.entries:
            reformat(entry.raw_text, "external_rx")
        return len(batch.entries)

    _, t_reformat = _timed("压密", do_reformat)

    # 归一层：当前默认无模型端点，归一未执行（如实计 0，不伪造耗时）
    from rxrec.export.manifest import ModelStats

    stats = ModelStats.from_env()
    t_normalize = 0.0
    normalize_note = "模型端点未配置，归一层未执行（降级态）" if not stats.executed else "归一已执行"

    findings, t_rules = _timed("规则判定", lambda: evaluate_findings(batch))

    from rxrec.export.review_table import write_review_table_csv

    out_dir = Path("/tmp/rxrec-benchmark-out")
    out_dir.mkdir(parents=True, exist_ok=True)
    _, t_export = _timed("导出", lambda: write_review_table_csv(out_dir / "review_table.csv", findings))

    total = t_parse + t_reformat + t_normalize + t_rules + t_export
    return {
        "machine": platform.platform(),
        "python": platform.python_version(),
        "sample": str(INBOX.relative_to(PROJECT_ROOT)),
        "entries": len(batch.entries),
        "findings": len(findings),
        "model_configured": stats.endpoint_configured,
        "model_executed": stats.executed,
        "normalize_note": normalize_note,
        "timings": {
            "解析": t_parse,
            "压密": t_reformat,
            "归一": t_normalize,
            "规则判定": t_rules,
            "导出": t_export,
            "合计": total,
        },
    }


def render_report(data: dict[str, object]) -> str:
    timings = data["timings"]
    rows = "\n".join(
        f"| {name} | {value:.4f} |" for name, value in timings.items() if name != "合计"
    )
    total = timings["合计"]
    per_case = total / 60  # 60 例标注集规模，换算每例实测（约数）
    return f"""# 人工基线对照与惊艳点测量

> 惊艳点必须是可复算的数字。40 分钟基线是**经验推断·待现场标定**，不是实测值；
> 本产品耗时是**实测**，测量条件写在下面，人工复核那一段不可省。

## 测量条件

- 样例：`{data['sample']}`（{data['entries']} 条用药，{data['findings']} 条判定）
- 机器：{data['machine']}
- Python：{data['python']}
- 模型调用：{'已配置端点' if data['model_configured'] else '端点未配置'} / {'已执行' if data['model_executed'] else '未执行（降级态）'}
- 归一：{data['normalize_note']}

## 旧做法（人工基线，经验推断·待现场标定）

| 步骤 | 经验耗时 |
|---|---|
{chr(10).join(f'| {i + 1}. {step} | 包含在合计内 |' for i, step in enumerate(MANUAL_STEPS))}
| 合计 | 约 {MANUAL_BASELINE_MINUTES} 分钟/例 |

> 这 {MANUAL_BASELINE_MINUTES} 分钟来自旧做法四步的岗位经验，**未经现场秒表标定**，
> 只作对照量级，不得当作实测值引用。

## 本产品实测（同一份样例、同一台机器）

| 阶段 | 耗时（秒） |
|---|---|
{rows}
| 合计（本批） | {total:.4f} |

本批 {data['entries']} 条用药合计 {total:.4f} 秒；按 60 例标注规模折算约
{per_case:.4f} 秒/例（**这是单批折算，不是 40 分钟那种逐例人工全流程**）。
模型调用单列：本轮{data['normalize_note']}，未把模型耗时混进规则耗时。

## 人工复核不可省

随机抽 {SPOT_CHECK_COUNT} 条判定，按结论的 evidence_refs 回原文逐条核对，
记录人工耗时。这一段是本产品的**必要成本**，不能被自动化省掉——
系统只给文书提示与依据出处，药师仍是第一责任人。抽查口径（含耗时）需现场标定时补齐，
本文件不虚构该数字。

## 结论

自动化把「抄条目 / 找通用名 / 翻规范 / 写复核单」四步压成一条命令；
「按结论回原文核对」仍由药师承担。基线与实测不是同一测量精度，比较时须同时看上面的标注。
"""


def main() -> int:
    data = measure()
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(render_report(data), encoding="utf-8")
    print(f"已写 {REPORT}：实测 {data['timings']['合计']:.4f} 秒 / {data['entries']} 条用药")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
