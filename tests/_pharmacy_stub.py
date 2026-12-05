"""仅供测试使用的本地药学工作站协议替身。

四个语义由 ``mode`` 控制：success / business_error / timeout / partial_success。
替身还模拟幂等键：同键同载荷重投返回同一回执号，同键异载荷返回业务冲突码。

**替身只在 tests 层**：产品代码不含任何本地地址字面量，端点只从环境变量读。
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from rxrec.export.reproducible import canonical_json
from rxrec.writeback.pharmacy import WRITEBACK_PATH


class PharmacyStub:
    """可启停的 HTTP 替身，记录每次请求便于行为断言。"""

    def __init__(self) -> None:
        self.mode = "success"
        self.requests: list[dict[str, Any]] = []
        self.receipts: dict[str, dict[str, str]] = {}
        self.fingerprints: dict[str, str] = {}
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                # 替身的 payload 与令牌不进日志。
                return

            def do_POST(self) -> None:  # noqa: N802 - http.server 固定方法名
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length else b"{}"
                body = json.loads(raw.decode("utf-8"))
                stub.requests.append(
                    {
                        "path": self.path,
                        "headers": dict(self.headers),
                        "body": body,
                    }
                )
                status, payload = stub._respond(self.path, dict(self.headers), body)
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._handler = Handler

    def start(self) -> "PharmacyStub":
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._server = None
        self._thread = None

    @property
    def base_url(self) -> str:
        assert self._server is not None, "替身未启动"
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def _respond(
        self,
        path: str,
        headers: dict[str, str],
        body: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        if path != WRITEBACK_PATH:
            return 404, {"error_code": "NOT_FOUND", "error_message": "路径不存在"}

        key = headers.get("Idempotency-Key") or ""
        fingerprint = canonical_json(body)
        if key in self.receipts:
            if self.fingerprints.get(key) != fingerprint:
                return 409, {"error_code": "IDEMPOTENCY_CONFLICT", "error_message": "同键异载荷"}
            return 409, {
                **self.receipts[key],
                "idempotent_replayed": True,
            }

        if self.mode == "timeout":
            # 让客户端先超时；记录键后再睡，重放时走幂等分支。
            self.receipts[key] = self._receipt("R-TIMEOUT")
            self.fingerprints[key] = fingerprint
            time.sleep(1.0)
            return 200, self.receipts[key]

        if self.mode == "business_error":
            return 422, {"error_code": "RX_V04", "error_message": "患者标识不匹配"}

        if self.mode == "partial_success":
            findings = list(body.get("findings") or [])
            accepted = findings[:1]
            rejected = findings[1:]
            receipt = self._receipt("R-PARTIAL")
            self.receipts[key] = receipt
            # 未收条目才是要重放的载荷；记它的指纹，重投时按幂等键匹配。
            retry_body = {**body, "findings": rejected}
            self.fingerprints[key] = canonical_json(retry_body)
            return 200, {
                **receipt,
                "receipt_status": "partial",
                "accepted": accepted,
                "rejected": rejected,
                "rejected_indices": list(range(1, len(findings))),
            }

        receipt = self._receipt("R-OK-0001")
        self.receipts[key] = receipt
        self.fingerprints[key] = fingerprint
        return 201, receipt

    @staticmethod
    def _receipt(receipt_no: str) -> dict[str, str]:
        return {
            "receipt_no": receipt_no,
            "receipt_status": "accepted",
            "server_time": "2026-11-18T10:20:30",
        }
