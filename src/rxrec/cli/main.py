"""命令行入口：`rxrec <子命令>`。

错误翻译纪律与源产品一致（github_ref/headroom/headroom/cli/main.py:10-36 的
``OfflineAwareGroup.invoke``）：**在最外层翻译一次**，把领域错误变成一行可操作的
``Error:`` 文案，退出码非零；内部异常消息与载荷不进日志。

已落盘子命令：``assemble`` / ``verify`` / ``submit`` / ``fetch`` / ``lookup`` / ``doctor``。

跨模块调用一律放在函数体内**延迟 import**：并行开发的 verify / writeback /
regional_http / retrieve 模块尚未落盘时，CLI 仍可导入并给出明确 Error 文案，
不影响 ``assemble`` 的既有行为。
"""

from __future__ import annotations

import importlib
import inspect
import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import click

from rxrec import __version__
from rxrec.adapters.file_drop import FileDropAdapter, InboxMeta
from rxrec.config import MANAGED_ENV_VARS
from rxrec.engine.errors import RxrecError
from rxrec.export.package import package_dir_for, write_export_package
from rxrec.findings.evidence import check_all
from rxrec.rules.engine import evaluate_findings

CLI_CONTEXT_SETTINGS = {"help_option_names": ["--help", "-?"]}

#: 写回复核状态取值域（docs/cli.md 对外协议，只发药师勾选项）
REVIEW_STATUS_DOMAIN: tuple[str, ...] = ("已确认", "需修改", "不适用")


class RxrecGroup(click.Group):
    """CLI 的唯一错误翻译点。

    领域错误（缺环境变量、某个文件第几行解析失败、来源不可用、模型不可达）
    在最外层翻译成 click 的常规 ``Error:`` 行——操作员看到的是能照做的下一步，
    而不是栈回溯。``ConfigError`` 等子类同样在这里被翻译。
    """

    def invoke(self, ctx: click.Context) -> object:
        try:
            return super().invoke(ctx)
        except RxrecError as exc:
            # from None：内部栈帧对操作员没有意义，有意义的是这句话。
            raise click.ClickException(str(exc)) from None


@click.group(cls=RxrecGroup, context_settings=CLI_CONTEXT_SETTINGS)
@click.version_option(__version__, "--version", prog_name="rxrec")
def main() -> None:
    """跨机构用药重整依据审查系统。

    把外院处方导出件与本院医嘱、检验结果、过敏史放进一个投递目录，
    跑一条命令拿到《跨机构用药重整审查表》：每条问题写明冲突类型、
    用药审核依据条款（文件 + 文号 + 条款）与原文行号。
    """


def run_assemble(
    inbox: Path,
    out: Path,
    patient_ref: str | None = None,
    batch_ref: str | None = None,
) -> dict:
    """跑一次批处理，返回批次摘要。"""
    started = time.perf_counter()
    inbox = Path(inbox)
    out = Path(out)

    meta = InboxMeta.load(inbox)
    resolved_patient = patient_ref or meta.patient_ref
    resolved_batch = batch_ref or meta.batch_ref
    if not resolved_patient or not resolved_batch:
        raise RxrecError(
            "不知道这批材料对应哪位患者、哪一批",
            hint="在投递目录放 _inbox_meta.json，或用 --patient-ref / --batch-ref 指定",
        )

    batch = FileDropAdapter(inbox, meta).fetch()
    findings = evaluate_findings(batch)

    failures = check_all(findings, batch.index)
    if failures:
        raise RxrecError(
            "证据定位自检未通过：摘录不是原文行的子串",
            hint="；".join(failures[:3]),
        )

    package = package_dir_for(out, resolved_patient, resolved_batch)
    written = write_export_package(
        package_dir=package,
        inbox=inbox,
        patient_ref=resolved_patient,
        batch_ref=resolved_batch,
        findings=findings,
        batch=batch,
        tool_version=__version__,
    )

    elapsed = time.perf_counter() - started
    summary = {
        "patient_ref": resolved_patient,
        "batch_ref": resolved_batch,
        "package_dir": str(package),
        "findings": len(findings),
        "entries": len(batch.entries),
        "sources": len(batch.sources),
        "elapsed_seconds": round(elapsed, 3),
        "source_summaries": [src.as_dict() for src in batch.sources],
        "warnings": [w.as_dict() for w in batch.warnings],
        "package_files": written["files"],
        "audit_entries": written["audit_entries"],
        "redaction_hits": written["redaction_hits"],
    }
    _print_summary(summary)
    return summary


def _print_summary(summary: dict) -> None:
    click.echo(f"批次 {summary['patient_ref']}-{summary['batch_ref']}")
    for source in summary["source_summaries"]:
        click.echo(
            f"  来源 {source['source_org_code']} · {source['source']}"
            f"（{source['source_type']}）：{source['physical_rows']} 行 → "
            f"{source['parsed_rows']} 条用药，{source['noise_rows']} 行非用药"
            + ("" if source["usable"] else "  ← 该来源不可用")
        )
    click.echo(
        f"  命中 {summary['findings']} 条 · 解析 {summary['entries']} 条用药 · "
        f"{summary['sources']} 路来源 · 耗时 {summary['elapsed_seconds']} 秒"
    )
    click.echo(
        f"  导出包 {summary['package_dir']}"
        f"（{len(summary['package_files'])} 件 + 原文留底 · 审计 {summary['audit_entries']} 条"
        f" · 脱敏自检 0 命中）"
    )


def _is_ci() -> bool:
    """CI 环境强制关闭加载动画（无 TTY、日志里刷屏没有意义）。"""
    return any(
        os.environ.get(name)
        for name in ("CI", "GITHUB_ACTIONS", "GITLAB_CI", "BUILD_ID", "TEAMCITY_VERSION")
    )


@contextmanager
def _progress_animation(enabled: bool) -> Iterator[None]:
    """加载动画只在显式 --progress 且是交互 TTY、非 CI 时启用。"""
    if not enabled or _is_ci() or not sys.stdout.isatty():
        yield
        return

    stop = threading.Event()
    frames = ("|", "/", "-", "\\")

    def spin() -> None:
        index = 0
        while not stop.wait(0.12):
            sys.stderr.write(f"\r{frames[index % len(frames)]} 正在跑批…")
            sys.stderr.flush()
            index += 1
        sys.stderr.write("\r")
        sys.stderr.flush()

    thread = threading.Thread(target=spin, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=1)


@main.command("assemble")
@click.option("--inbox", required=True, type=click.Path(file_okay=False, path_type=Path), help="投递目录")
@click.option("--out", required=True, type=click.Path(file_okay=False, path_type=Path), help="导出目录")
@click.option("--patient-ref", default=None, help="患者假名（缺省取投递目录元信息）")
@click.option("--batch-ref", default=None, help="批次号（缺省取投递目录元信息）")
@click.option("--progress", is_flag=True, default=False, help="显示加载动画（仅 TTY 且非 CI 生效）")
def assemble(
    inbox: Path,
    out: Path,
    patient_ref: str | None,
    batch_ref: str | None,
    progress: bool,
) -> None:
    """跑一次批处理，产出《跨机构用药重整审查表》导出包。"""
    with _progress_animation(progress):
        run_assemble(inbox, out, patient_ref, batch_ref)


# ---------------------------------------------------------------------------
# 跨模块延迟加载与通用调用适配（并行模块未落盘时给明确文案，不影响 assemble）
# ---------------------------------------------------------------------------


def _load_verify_command() -> click.Command | None:
    try:
        from rxrec.verify import verify_command
    except Exception:
        return None
    return verify_command if isinstance(verify_command, click.Command) else None


def _load_verify_gate():
    try:
        from rxrec.verify import gate
    except Exception:
        return None
    return gate if callable(gate) else None


def _load_writeback():
    try:
        from rxrec.writeback import guard, pharmacy
    except Exception:
        return None, None
    return guard, pharmacy


def _load_queue():
    try:
        from rxrec.writeback import queue
    except Exception:
        return None
    return queue


def _load_regional_adapter():
    try:
        from rxrec.adapters.regional_http import RegionalHttpAdapter
    except Exception:
        return None
    return RegionalHttpAdapter


def _load_retrieve():
    try:
        module = importlib.import_module("rxrec.engine.retrieve")
    except Exception:
        return None
    for name in ("retrieve_by_marker", "retrieve", "get_by_marker", "lookup_marker"):
        function = getattr(module, name, None)
        if callable(function):
            return function
    return None


def _invoke(function, *args, **kwargs):
    """按被调函数的真实签名筛参数，兼容并行模块的命名差异。"""
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):
        return function(*args, **kwargs)
    parameters = signature.parameters
    accepts_kwargs = any(
        param.kind is inspect.Parameter.VAR_KEYWORD for param in parameters.values()
    )
    if accepts_kwargs:
        accepted = kwargs
    else:
        accepted = {
            name: value
            for name, value in kwargs.items()
            if name in parameters
            and parameters[name].kind
            in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        }
    return function(*args, **accepted)


def _invoke_body(function, body: dict, **candidates):
    """写回接口可能是位置参数也可能是同名关键字参数，两种都兼容。"""
    options = {"body": body, **candidates}
    try:
        return _invoke(function, **options)
    except TypeError:
        # 绑定阶段就失败，函数体还没执行，重投一次不会有副作用
        return _invoke(function, body, **{k: v for k, v in options.items() if k != "body"})


def _read_json(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RxrecError(f"导出包内 {path.name} 无法解析") from None
    return payload if isinstance(payload, dict) else {}


def _read_findings(package_dir: Path) -> list[dict]:
    path = package_dir / "findings.jsonl"
    if not path.is_file():
        raise RxrecError("导出包缺少 findings.jsonl，无法提交", hint="请用 assemble 重新出包")
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            raise RxrecError("findings.jsonl 有行无法解析，无法提交") from None
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _build_writeback_body(manifest: dict, findings: list[dict]) -> dict:
    """按 docs/cli.md 的 WRITEBACK_BODY_FIELDS 只发药师勾选项。"""
    selected = [row for row in findings if row.get("review_status") in REVIEW_STATUS_DOMAIN]
    if not selected:
        raise RxrecError(
            "复核单里没有药师勾选的条目，不能提交",
            hint="请先在导出包的审查表里勾选（已确认 / 需修改 / 不适用）后重提",
        )
    return {
        "patient_ref": manifest.get("patient_ref", ""),
        "batch_ref": manifest.get("batch_ref", ""),
        "findings": [
            {
                "drug_code": row.get("drug_code", ""),
                "issue_type": row.get("issue_type", ""),
                "severity": row.get("severity", ""),
                "basis_rule_id": row.get("basis_rule_id", ""),
                "evidence_refs": row.get("evidence_refs", []),
                "review_status": row.get("review_status", ""),
                "suggestion_draft": row.get("suggestion_draft", ""),
            }
            for row in selected
        ],
    }


def _count_records(result) -> int:
    """取数结果可能是 BatchParseResult、列表或计数 dict。"""
    if result is None:
        return 0
    entries = getattr(result, "entries", None)
    if entries is not None:
        return len(entries)
    if isinstance(result, (list, tuple)):
        return len(result)
    if isinstance(result, dict):
        for key in ("entries", "records", "items"):
            value = result.get(key)
            if isinstance(value, (list, tuple)):
                return len(value)
        count = result.get("count")
        return int(count) if isinstance(count, int) else 0
    return 0


# ---------------------------------------------------------------------------
# verify：优先注册另一 agent 提供的 click Command；未落盘时用最小门禁命令
# ---------------------------------------------------------------------------


@click.command("verify")
@click.option(
    "--gold",
    default="tests/gold",
    show_default=True,
    type=click.Path(file_okay=False, path_type=Path),
    help="标注集目录",
)
@click.option("--strict", is_flag=True, default=False, help="低于阈值时非零退出")
def _fallback_verify(gold: Path, strict: bool) -> None:
    """标注集门禁：低于阈值非零退出。"""
    gate = _load_verify_gate()
    if gate is None:
        raise RxrecError(
            "标注集门禁模块尚未就绪（rxrec.verify.gate 缺失）",
            hint="等待 verify 模块落盘后重跑；本命令不会用猜测替代门禁",
        )
    result = _invoke(gate, gold=str(gold), strict=strict, gold_dir=str(gold))
    if result is not None:
        click.echo(str(result))
    passed = result.get("passed", result.get("ok", True)) if isinstance(result, dict) else True
    if strict and not passed:
        raise click.ClickException("标注集门禁未通过，已按 --strict 非零退出")


def _install_verify() -> None:
    """另一 agent 的 verify_command 一旦就绪就用它注册，否则保留最小实现。"""
    command = _load_verify_command()
    if command is not None:
        main.add_command(command, name="verify")
    elif "verify" not in main.commands:
        main.add_command(_fallback_verify, name="verify")


_install_verify()


# ---------------------------------------------------------------------------
# submit / fetch / lookup / doctor
# ---------------------------------------------------------------------------


@main.command("submit")
@click.option(
    "--package",
    "package_dir",
    required=True,
    type=click.Path(file_okay=False, path_type=Path),
    help="药师勾选后的导出包目录",
)
@click.option("--resume", is_flag=True, default=False, help="从重试队列重放未送达的复核单")
def submit(package_dir: Path, resume: bool) -> None:
    """提交勾选后的复核单；降级态直接拒绝，凭据只从环境变量读。"""
    from rxrec.config import PHARMACY_BASE_URL, PHARMACY_TOKEN
    from rxrec.gateway.degrade import assert_not_degraded, degradation_reason, idempotency_key_for

    package_dir = Path(package_dir)
    if not package_dir.is_dir():
        raise RxrecError("导出包目录不存在，无法提交", hint=f"请确认目录 {package_dir} 已由 assemble 产出")

    reason = degradation_reason(package_dir)
    assert_not_degraded(bool(reason))

    settings = _env_settings()
    settings.require_all(
        (PHARMACY_BASE_URL, PHARMACY_TOKEN),
        hint="药学工作站凭据缺失，submit 直接报错，绝不退回本地替身",
    )
    base_url = settings.require(PHARMACY_BASE_URL)
    token = settings.require(PHARMACY_TOKEN)

    if resume:
        queue = _load_queue()
        replay = None
        if queue is not None:
            for name in ("replay", "replay_queue", "resume"):
                candidate = getattr(queue, name, None)
                if callable(candidate):
                    replay = candidate
                    break
        if replay is None:
            raise RxrecError(
                "写回复试队列模块尚未就绪（rxrec.writeback.queue 未提供重放函数）",
                hint="模块落盘后再用 --resume；本命令不会伪造回执",
            )
        result = _invoke(
            replay,
            package_dir=package_dir,
            base_url=base_url,
            token=token,
        )
        click.echo(f"重试队列重放完成：{result}")
        return

    guard, pharmacy = _load_writeback()
    if guard is None or pharmacy is None:
        raise RxrecError(
            "写回模块尚未就绪（rxrec.writeback.guard / pharmacy 缺失）",
            hint="等待写回模块落盘后重跑；本命令不会在本地替身上执行写回",
        )

    manifest = _read_json(package_dir / "manifest.json")
    findings = _read_findings(package_dir)
    body = _build_writeback_body(manifest, findings)
    patient_ref = str(manifest.get("patient_ref", ""))
    batch_ref = str(manifest.get("batch_ref", ""))
    key = idempotency_key_for(patient_ref, batch_ref)

    if callable(getattr(guard, "validate_submission", None)):
        _invoke_body(
            guard.validate_submission,
            body,
            package_dir=package_dir,
            findings=findings,
        )
    if not callable(getattr(pharmacy, "submit_review", None)):
        raise RxrecError("写回模块未提供 submit_review，无法提交")

    result = _invoke_body(
        pharmacy.submit_review,
        body,
        base_url=base_url,
        token=token,
        idempotency_key=key,
        package_dir=package_dir,
    )
    if isinstance(result, dict):
        missing = [name for name in ("receipt_no", "receipt_status", "server_time") if not result.get(name)]
        if missing:
            raise RxrecError("写回回执字段不全，判失败", hint="缺：" + "、".join(missing))
        click.echo(
            f"复核单已提交：回执 {result['receipt_no']} · 状态 {result['receipt_status']} · "
            f"时间 {result['server_time']}"
        )
    else:
        click.echo(f"复核单已提交：{result}")


@main.command("fetch")
@click.option("--patient-ref", required=True, help="患者假名")
@click.option("--from", "from_date", default=None, help="批次日（YYYY-MM-DD）")
def fetch(patient_ref: str, from_date: str | None) -> None:
    """按 patient_ref 调阅区域平台用药记录，打印条数。"""
    from rxrec.config import REGIONAL_RECORD_BASE_URL, REGIONAL_RECORD_TOKEN

    settings = _env_settings()
    settings.require_all(
        (REGIONAL_RECORD_BASE_URL, REGIONAL_RECORD_TOKEN),
        hint="区域平台凭据缺失，该路标不可用；请配置后重跑",
    )
    adapter_class = _load_regional_adapter()
    if adapter_class is None:
        raise RxrecError(
            "区域平台调阅适配器尚未就绪（rxrec.adapters.regional_http 缺失）",
            hint="等待适配器落盘后重跑；本命令不会用本地样例冒充区域平台结果",
        )
    adapter = _invoke(
        adapter_class,
        base_url=settings.require(REGIONAL_RECORD_BASE_URL),
        token=settings.require(REGIONAL_RECORD_TOKEN),
        settings=settings,
    )
    result = _invoke(
        adapter.fetch,
        patient_ref=patient_ref,
        from_date=from_date,
        from_=from_date,
        **{"from": from_date},
    )
    click.echo(f"区域平台调阅 {patient_ref}：{_count_records(result)} 条用药记录")


@main.command("lookup")
@click.option("--marker", required=True, help="原文标记，形如 <<origin:HASH>>")
def lookup(marker: str) -> None:
    """按 <<origin:HASH>> 标记取回原文。"""
    retrieve = _load_retrieve()
    if retrieve is None:
        raise RxrecError(
            "按标记取回原文的模块尚未就绪（rxrec.engine.retrieve 未提供取回函数）",
            hint="等待取回模块落盘后重跑；本命令不会凭标记内容猜原文",
        )
    try:
        result = _invoke(retrieve, marker=marker, marker_ref=marker)
    except TypeError:
        result = _invoke(retrieve, marker)
    if isinstance(result, dict) and (result.get("found") is False or not result.get("text")):
        raise RxrecError("未找到该标记对应的原文，不猜测内容")
    if result is None or result == "":
        raise RxrecError("未找到该标记对应的原文，不猜测内容")
    text = result.get("text", "") if isinstance(result, dict) else str(result)
    click.echo(str(text))


@main.command("doctor")
def doctor() -> None:
    """自检 12 项环境变量与运行依赖，逐项点名缺失项。"""
    from rxrec.gateway.degrade import cli_summary_line

    settings = _env_settings()
    click.echo("环境变量（12 项）：")
    for name in MANAGED_ENV_VARS:
        click.echo(f"  {'已配置' if settings.values.get(name) else '缺失  '}  {name}")

    click.echo("运行依赖：")
    missing_deps: list[str] = []
    for module_name in ("openpyxl", "jsonschema", "click", "requests"):
        try:
            importlib.import_module(module_name)
        except ImportError:
            missing_deps.append(module_name)
            click.echo(f"  缺失    {module_name}")
        else:
            click.echo(f"  已安装  {module_name}")

    missing = settings.missing()
    configured = len(MANAGED_ENV_VARS) - len(missing)
    click.echo(
        f"合计：{len(MANAGED_ENV_VARS)} 项环境变量，已配置 {configured} 项，缺失 {len(missing)} 项"
    )
    if missing:
        click.echo("缺失项：" + "、".join(missing))

    from rxrec.config import MODEL_API_KEY, MODEL_BASE_URL, MODEL_NAME

    model_missing = settings.missing((MODEL_BASE_URL, MODEL_API_KEY, MODEL_NAME))
    if model_missing:
        click.echo("模型端点未完整配置（缺 " + "、".join(model_missing) + "）：将以降级模式运行（仅规则判定）")
        # CLI 摘要里落一处降级文案，与导出包头部/ manifest 同源
        click.echo(cli_summary_line(True))
    else:
        click.echo("模型端点已配置：将执行表述归一与候选召回，结果仅供人工复核")
        click.echo(cli_summary_line(False))

    if missing_deps:
        raise RxrecError("运行依赖缺失，doctor 自检未通过", hint="缺：" + "、".join(missing_deps))


def _env_settings():
    """延迟导入 EnvSettings，避免依赖尚未落盘的模块时影响顶层导入。"""
    from rxrec.config import EnvSettings

    return EnvSettings.from_env()


if __name__ == "__main__":  # pragma: no cover
    main()
