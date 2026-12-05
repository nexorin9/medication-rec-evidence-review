#!/usr/bin/env bash
# 可重复验证脚本（task 16）：任一步失败即非零退出。
# ASCII-only，便于跨平台直接执行。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "[1/4] pip install -e ."
python -m pip install -e . -q

echo "[2/4] rxrec doctor"
python -m rxrec doctor

echo "[3/4] rxrec assemble --inbox tests/samples/inbox --out out"
python -m rxrec assemble --inbox tests/samples/inbox --out out

echo "[4/4] rxrec verify"
python -m rxrec verify

echo "ALL CHECKS PASSED"
