from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx

from writeprd.config import ConfigBundle, load_config
from writeprd.webhook import FeishuWebhookProcessor, WebhookError


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class FeishuSmokeClient:
    def __init__(self, config: ConfigBundle) -> None:
        self.config = config
        self.client = httpx.Client(timeout=20)

    def _validate(self) -> None:
        if self.config.feishu.app_id == "your_app_id" or self.config.feishu.receive_id == "your_receive_id":
            raise RuntimeError("Feishu config still contains placeholder values")
        self.config.feishu_app_secret()

    def _tenant_access_token(self) -> str:
        self._validate()
        url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
        payload = {
            "app_id": self.config.feishu.app_id,
            "app_secret": self.config.feishu_app_secret(),
        }
        response = self.client.post(url, json=payload)
        response.raise_for_status()
        body = response.json()
        token = body.get("tenant_access_token")
        if not token:
            raise RuntimeError(f"Failed to obtain tenant access token: {body}")
        return token

    def send_text(self, text: str) -> str:
        url = f"https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type={self.config.feishu.receive_id_type}"
        payload = {
            "receive_id": self.config.feishu.receive_id,
            "msg_type": "text",
            "content": json.dumps({"text": text}, ensure_ascii=False),
        }
        response = self.client.post(
            url,
            headers={"Authorization": f"Bearer {self._tenant_access_token()}"},
            json=payload,
        )
        response.raise_for_status()
        body = response.json()
        message_id = body.get("data", {}).get("message_id")
        if not message_id:
            raise RuntimeError(f"Failed to send Feishu message: {body}")
        return message_id


class _ProbeWorkflow:
    def __init__(self, config: ConfigBundle) -> None:
        self.services = type("ProbeServices", (), {"config": config})()
        self.last_reply: dict[str, Any] | None = None

    def find_task_for_incoming_message(self, reply_to_ids: list[str]) -> str | None:
        return "feishu_smoke_test"

    def reply(self, task_id: str, text: str):  # noqa: ANN001
        self.last_reply = {
            "task_id": task_id,
            "text": text,
            "received_at": utc_now_iso(),
        }
        return _ProbeState()

    def resume(self, task_id: str):  # noqa: ANN001
        return _ProbeState()


class _ProbeState:
    status = type("ValueObject", (), {"value": "BLOCKED_BY_QUESTION"})()


class _SmokeWebhookHandler(BaseHTTPRequestHandler):
    processor: FeishuWebhookProcessor | None = None
    expected_path: str = "/feishu/webhook"
    log_path: Path

    def do_POST(self) -> None:  # noqa: N802
        if self.path != self.expected_path:
            self._write_json(HTTPStatus.NOT_FOUND, {"code": 404, "msg": "not_found"})
            return

        content_length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(content_length)
        try:
            self._append_log({"received_at": utc_now_iso(), "raw": body.decode("utf-8", errors="replace")})
            if self.processor is None:
                raise WebhookError("Webhook processor is not configured")
            response = self.processor.process(body)
            workflow = self.processor.workflow
            last_reply = getattr(workflow, "last_reply", None)
            if last_reply:
                self._append_log({"event": "text_message", **last_reply})
                workflow.last_reply = None
            self._write_json(response.status_code, response.payload)
        except WebhookError as exc:
            self._append_log({"event": "webhook_error", "message": str(exc), "received_at": utc_now_iso()})
            self._write_json(HTTPStatus.BAD_REQUEST, {"code": 400, "msg": str(exc)})
        except Exception as exc:  # pragma: no cover
            self._append_log({"event": "unexpected_error", "message": str(exc), "received_at": utc_now_iso()})
            self._write_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"code": 500, "msg": str(exc)})

    def log_message(self, format: str, *args: object) -> None:  # noqa: A003
        return

    def _write_json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _append_log(self, payload: dict[str, Any]) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def send_probe(config: ConfigBundle, text: str) -> None:
    client = FeishuSmokeClient(config)
    message_id = client.send_text(text)
    print("Sent Feishu probe message successfully.")
    print(f"message_id={message_id}")
    print("Now reply to that message in Feishu and keep the local webhook probe running.")


def serve_probe(config: ConfigBundle) -> None:
    workflow = _ProbeWorkflow(config)
    processor = FeishuWebhookProcessor(workflow)  # type: ignore[arg-type]
    handler = type("ConfiguredSmokeWebhookHandler", (_SmokeWebhookHandler,), {})
    handler.processor = processor
    handler.expected_path = config.app.webhook_path
    handler.log_path = config.runs_dir / "feishu_smoke_test" / "received_messages.jsonl"
    server = ThreadingHTTPServer((config.app.webhook_host, config.app.webhook_port), handler)
    print(f"Feishu smoke webhook listening on http://{config.app.webhook_host}:{config.app.webhook_port}{config.app.webhook_path}")
    print(f"Received messages will be appended to {handler.log_path}")
    server.serve_forever()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Smoke test for Feishu send/receive connectivity.")
    parser.add_argument("--project-root", type=Path, default=None, help="Project root containing config/ and .env")
    subparsers = parser.add_subparsers(dest="command", required=True)

    send_parser = subparsers.add_parser("send", help="Send a plain text probe message to the configured Feishu target")
    send_parser.add_argument(
        "--text",
        default="WritePRD 飞书链路测试：如果你收到这条消息，请直接回复“收到”，用于验证发送和 webhook 接收。",
        help="Text to send",
    )

    subparsers.add_parser("serve", help="Run a minimal webhook receiver and append received text messages to a log file")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    config = load_config(args.project_root)
    if args.command == "send":
        send_probe(config, args.text)
        return
    serve_probe(config)


if __name__ == "__main__":
    main()
