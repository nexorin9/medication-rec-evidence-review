"""六子命令的成功/错误路径与退出码断言。

涉及外发的命令只注入测试层替身或测参数与错误路径，绝不打真实网络；
doctor 缺项断言逐项点名 12 个环境变量。
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import click
import pytest
from click.testing import CliRunner

import importlib

from rxrec.cli.main import main

# rxrec.cli 包把 main 重新导出，直接 import rxrec.cli.main 会拿到命令对象而非模块
cli_mod = importlib.import_module("rxrec.cli.main")
from rxrec.config import MANAGED_ENV_VARS

PROJECT_ROOT = Path(__file__).resolve().parents[1]
INBOX = PROJECT_ROOT / "tests" / "samples" / "inbox"


@pytest.fixture()
def runner():
    return CliRunner()


def _make_package(tmp_path: Path, *, degraded: bool = False) -> Path:
    package = tmp_path / "PX-1-B-1"
    package.mkdir(parents=True, exist_ok=True)
    manifest = {
        "patient_ref": "PX-1",
        "batch_ref": "B-1",
        "model": {"degraded": degraded},
    }
    (package / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    finding = {
        "finding_id": "F-1",
        "drug_code": "X",
        "issue_type": "cross_org_duplicate",
        "severity": "high",
        "basis_rule_id": "C1",
        "evidence_refs": [],
        "review_status": "已确认",
        "suggestion_draft": "人工已勾选",
    }
    (package / "findings.jsonl").write_text(
        json.dumps(finding, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return package


def _clear(monkeypatch, names) -> None:
    for name in names:
        monkeypatch.delenv(name, raising=False)


def test_six_commands_are_registered() -> None:
    for name in ("assemble", "verify", "submit", "fetch", "lookup", "doctor"):
        assert name in main.commands


def test_assemble_success_and_progress_option(tmp_path: Path, runner) -> None:
    result = runner.invoke(
        main,
        [
            "assemble",
            "--inbox",
            str(INBOX),
            "--out",
            str(tmp_path),
            "--progress",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "命中 1 条" in result.output
    # 非 TTY 下 --progress 强制关闭动画，不污染摘要
    assert "\r" not in result.output


def test_assemble_error_path_exit_code(tmp_path: Path, runner) -> None:
    result = runner.invoke(
        main,
        ["assemble", "--inbox", str(tmp_path / "missing"), "--out", str(tmp_path / "out")],
    )
    assert result.exit_code != 0
    assert "Error:" in result.output


def test_verify_registration_and_fallback_paths(monkeypatch, runner) -> None:
    """verify_command 缺席时用最小门禁命令；模块替身可驱动成功/严格失败。"""
    original = main.commands.get("verify")
    try:
        monkeypatch.setattr(cli_mod, "_load_verify_command", lambda: None)
        cli_mod._install_verify()
        main.add_command(cli_mod._fallback_verify, name="verify")
        assert "verify" in main.commands
        help_result = runner.invoke(main, ["verify", "--help"])
        assert help_result.exit_code == 0
        assert "--gold" in help_result.output

        monkeypatch.setattr(cli_mod, "_load_verify_gate", lambda: None)
        missing = runner.invoke(main, ["verify"])
        assert missing.exit_code != 0
        assert "门禁模块尚未就绪" in missing.output

        monkeypatch.setattr(
            cli_mod,
            "_load_verify_gate",
            lambda: lambda **kwargs: {"passed": True, "score": 1.0},
        )
        ok = runner.invoke(main, ["verify", "--gold", "tests/gold"])
        assert ok.exit_code == 0
        assert "score" in ok.output

        monkeypatch.setattr(
            cli_mod,
            "_load_verify_gate",
            lambda: lambda **kwargs: {"passed": False},
        )
        strict = runner.invoke(main, ["verify", "--strict"])
        assert strict.exit_code != 0
        assert "门禁未通过" in strict.output
    finally:
        if original is not None:
            main.add_command(original, name="verify")


def test_verify_uses_registered_command_when_available(monkeypatch) -> None:
    original = main.commands.get("verify")
    try:
        @click.command()
        def injected():
            click.echo("来自 verify_command")

        monkeypatch.setattr(cli_mod, "_load_verify_command", lambda: injected)
        cli_mod._install_verify()
        assert main.commands["verify"] is injected
    finally:
        if original is not None:
            main.add_command(original, name="verify")


def test_submit_rejects_degraded_package(tmp_path: Path, monkeypatch, runner) -> None:
    package = _make_package(tmp_path, degraded=True)
    monkeypatch.setenv("PHARMACY_BASE_URL", "https://pharmacy.example-hospital.local")
    monkeypatch.setenv("PHARMACY_TOKEN", "token")
    result = runner.invoke(main, ["submit", "--package", str(package)])
    assert result.exit_code != 0
    assert "禁止写回" in result.output


def test_submit_missing_credentials_names_variable(tmp_path: Path, monkeypatch, runner) -> None:
    package = _make_package(tmp_path)
    _clear(monkeypatch, ("PHARMACY_BASE_URL", "PHARMACY_TOKEN"))
    result = runner.invoke(main, ["submit", "--package", str(package)])
    assert result.exit_code != 0
    assert "PHARMACY_BASE_URL" in result.output


def test_submit_success_and_idempotency_key(tmp_path: Path, monkeypatch, runner) -> None:
    package = _make_package(tmp_path)
    monkeypatch.setenv("PHARMACY_BASE_URL", "https://pharmacy.example-hospital.local")
    monkeypatch.setenv("PHARMACY_TOKEN", "token")
    seen = {}

    def validate(body, package_dir=None, findings=None):
        seen["validated"] = body
        return body

    def submit(body, base_url="", token="", idempotency_key="", package_dir=None):
        seen["key"] = idempotency_key
        return {
            "receipt_no": "R-1",
            "receipt_status": "已受理",
            "server_time": "2026-11-24T00:00:00",
        }

    guard = SimpleNamespace(validate_submission=validate)
    pharmacy = SimpleNamespace(submit_review=submit)
    monkeypatch.setattr(cli_mod, "_load_writeback", lambda: (guard, pharmacy))

    result = runner.invoke(main, ["submit", "--package", str(package)])
    assert result.exit_code == 0, result.output
    assert "回执 R-1" in result.output
    assert len(seen["key"]) == 64
    assert seen["validated"]["findings"][0]["review_status"] == "已确认"


def test_submit_incomplete_receipt_fails(tmp_path: Path, monkeypatch, runner) -> None:
    package = _make_package(tmp_path)
    monkeypatch.setenv("PHARMACY_BASE_URL", "https://pharmacy.example-hospital.local")
    monkeypatch.setenv("PHARMACY_TOKEN", "token")
    guard = SimpleNamespace(validate_submission=lambda body, **kwargs: body)
    pharmacy = SimpleNamespace(submit_review=lambda body, **kwargs: {"receipt_no": "R-1"})
    monkeypatch.setattr(cli_mod, "_load_writeback", lambda: (guard, pharmacy))
    result = runner.invoke(main, ["submit", "--package", str(package)])
    assert result.exit_code != 0
    assert "回执字段不全" in result.output


def test_submit_resume_replays_queue(tmp_path: Path, monkeypatch, runner) -> None:
    package = _make_package(tmp_path)
    monkeypatch.setenv("PHARMACY_BASE_URL", "https://pharmacy.example-hospital.local")
    monkeypatch.setenv("PHARMACY_TOKEN", "token")
    called = {}

    def replay(package_dir=None, base_url="", token=""):
        called["ok"] = True
        return "已重放 2 条"

    monkeypatch.setattr(cli_mod, "_load_queue", lambda: SimpleNamespace(replay=replay))
    result = runner.invoke(main, ["submit", "--package", str(package), "--resume"])
    assert result.exit_code == 0, result.output
    assert "已重放 2 条" in result.output
    assert called["ok"] is True


def test_submit_resume_without_module_fails(tmp_path: Path, monkeypatch, runner) -> None:
    package = _make_package(tmp_path)
    monkeypatch.setenv("PHARMACY_BASE_URL", "https://pharmacy.example-hospital.local")
    monkeypatch.setenv("PHARMACY_TOKEN", "token")
    monkeypatch.setattr(cli_mod, "_load_queue", lambda: None)
    result = runner.invoke(main, ["submit", "--package", str(package), "--resume"])
    assert result.exit_code != 0
    assert "队列模块尚未就绪" in result.output


def test_fetch_success_with_injected_adapter(monkeypatch, runner) -> None:
    monkeypatch.setenv("REGIONAL_RECORD_BASE_URL", "https://regional.example-hospital.local")
    monkeypatch.setenv("REGIONAL_RECORD_TOKEN", "token")

    class FakeAdapter:
        def __init__(self, base_url="", token="", settings=None):
            self.base_url = base_url

        def fetch(self, patient_ref, from_date=None, from_=None, **kwargs):
            assert patient_ref == "PX-1"
            return SimpleNamespace(entries=[1, 2, 3])

    monkeypatch.setattr(cli_mod, "_load_regional_adapter", lambda: FakeAdapter)
    result = runner.invoke(main, ["fetch", "--patient-ref", "PX-1", "--from", "2026-11-18"])
    assert result.exit_code == 0, result.output
    assert "3 条用药记录" in result.output


def test_fetch_missing_credentials_names_variable(monkeypatch, runner) -> None:
    _clear(monkeypatch, ("REGIONAL_RECORD_BASE_URL", "REGIONAL_RECORD_TOKEN"))
    result = runner.invoke(main, ["fetch", "--patient-ref", "PX-1"])
    assert result.exit_code != 0
    assert "REGIONAL_RECORD_BASE_URL" in result.output


def test_lookup_success_and_missing_module(monkeypatch, runner) -> None:
    monkeypatch.setattr(cli_mod, "_load_retrieve", lambda: lambda marker: "原文行内容")
    ok = runner.invoke(main, ["lookup", "--marker", "<<origin:ABC>>"])
    assert ok.exit_code == 0, ok.output
    assert "原文行内容" in ok.output

    monkeypatch.setattr(cli_mod, "_load_retrieve", lambda: None)
    missing = runner.invoke(main, ["lookup", "--marker", "<<origin:ABC>>"])
    assert missing.exit_code != 0
    assert "取回原文的模块尚未就绪" in missing.output


def test_lookup_not_found_is_error(monkeypatch, runner) -> None:
    monkeypatch.setattr(cli_mod, "_load_retrieve", lambda: lambda marker: None)
    result = runner.invoke(main, ["lookup", "--marker", "<<origin:ABC>>"])
    assert result.exit_code != 0
    assert "未找到" in result.output


def test_doctor_names_all_twelve_vars_and_degrades(monkeypatch, runner) -> None:
    _clear(monkeypatch, MANAGED_ENV_VARS)
    result = runner.invoke(main, ["doctor"])
    assert result.exit_code == 0, result.output
    for name in MANAGED_ENV_VARS:
        assert name in result.output
    assert "缺失 12 项" in result.output
    assert "将以降级模式运行（仅规则判定）" in result.output
    for module_name in ("openpyxl", "jsonschema", "click", "requests"):
        assert module_name in result.output
    assert "Traceback" not in result.output
