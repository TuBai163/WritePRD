from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from typing import Any

from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from writeprd.config import ConfigBundle
from writeprd.models import TaskStatus
from writeprd.workflow import WorkflowApplication


logger = logging.getLogger(__name__)


class WebhookError(RuntimeError):
    pass


@dataclass
class WebhookResponse:
    status_code: int
    payload: dict[str, Any]


class FeishuWebhookProcessor:
    _MAX_PROCESSED_EVENTS = 10_000

    def __init__(self, workflow: WorkflowApplication) -> None:
        self.workflow = workflow
        self.config: ConfigBundle = workflow.services.config
        self._processed_event_ids: dict[str, None] = {}
        self._processed_event_ids_lock = Lock()

    def process(self, body: bytes) -> WebhookResponse:
        if not body.strip():
            raise WebhookError("Empty request body")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WebhookError(f"Invalid JSON payload: {exc}") from exc
        payload = self._maybe_decrypt(payload)
        if payload.get("type") == "url_verification":
            self._validate_token(payload.get("token"))
            logger.info("Feishu webhook url_verification accepted")
            return WebhookResponse(HTTPStatus.OK, {"challenge": payload["challenge"]})
        if payload.get("schema") != "2.0":
            logger.info("Feishu webhook ignored payload without schema 2.0")
            return WebhookResponse(HTTPStatus.OK, {"code": 0, "msg": "ignored"})

        header = payload.get("header", {})
        event_id = header.get("event_id", "")
        if event_id and self._is_duplicate_event(event_id):
            logger.info("Feishu webhook duplicate event ignored: event_id=%s", event_id)
            return WebhookResponse(HTTPStatus.OK, {"code": 0, "msg": "duplicate"})
        if header.get("event_type") != "im.message.receive_v1":
            logger.info(
                "Feishu webhook ignored unsupported event type: event_id=%s event_type=%s",
                event_id,
                header.get("event_type"),
            )
            return WebhookResponse(HTTPStatus.OK, {"code": 0, "msg": "ignored"})

        event = payload.get("event", {})
        message = event.get("message", {})
        if message.get("message_type") != "text":
            logger.info(
                "Feishu webhook ignored unsupported message type: event_id=%s message_type=%s",
                event_id,
                message.get("message_type"),
            )
            return WebhookResponse(HTTPStatus.OK, {"code": 0, "msg": "ignored"})

        content = json.loads(message.get("content", "{}"))
        text = content.get("text", "").strip()
        if not text:
            logger.info("Feishu webhook ignored empty text message: event_id=%s", event_id)
            return WebhookResponse(HTTPStatus.OK, {"code": 0, "msg": "ignored"})

        reply_to_ids = [value for value in [message.get("root_id"), message.get("parent_id"), message.get("message_id")] if value]
        route = self.workflow.find_task_for_incoming_message(reply_to_ids)
        task_id = route.task_id
        if not task_id:
            if route.route_type == "ambiguous_waiting_tasks":
                logger.warning(
                    "Feishu webhook could not match task due to multiple waiting tasks: event_id=%s reply_to_ids=%s route_type=%s",
                    event_id,
                    reply_to_ids,
                    route.route_type,
                )
            else:
                logger.warning(
                    "Feishu webhook could not match task: event_id=%s reply_to_ids=%s route_type=%s",
                    event_id,
                    reply_to_ids,
                    route.route_type,
                )
            return WebhookResponse(HTTPStatus.NOT_FOUND, {"code": 404, "msg": "task_not_found"})
        if route.route_type == "single_waiting_task_fallback":
            logger.warning(
                "Feishu webhook matched single waiting task fallback: event_id=%s reply_to_ids=%s task_id=%s route_type=%s",
                event_id,
                reply_to_ids,
                task_id,
                route.route_type,
            )
        else:
            logger.info(
                "Feishu webhook matched task: event_id=%s reply_to_ids=%s task_id=%s route_type=%s",
                event_id,
                reply_to_ids,
                task_id,
                route.route_type,
            )

        state = self.workflow.reply(task_id, text)

        if event_id:
            self._remember_event_id(event_id)
        logger.info(
            "Feishu webhook processed: event_id=%s task_id=%s status=%s route_type=%s",
            event_id,
            task_id,
            state.status.value,
            route.route_type,
        )
        return WebhookResponse(HTTPStatus.OK, {"code": 0, "msg": "ok", "task_id": task_id, "status": state.status.value})

    def _is_duplicate_event(self, event_id: str) -> bool:
        with self._processed_event_ids_lock:
            return event_id in self._processed_event_ids

    def _remember_event_id(self, event_id: str) -> None:
        with self._processed_event_ids_lock:
            self._processed_event_ids[event_id] = None
            if len(self._processed_event_ids) > self._MAX_PROCESSED_EVENTS:
                oldest = next(iter(self._processed_event_ids))
                self._processed_event_ids.pop(oldest, None)

    def _validate_token(self, provided: str | None) -> None:
        expected = self.config.feishu_verification_token()
        if provided != expected:
            raise WebhookError("Invalid Feishu verification token")

    def _maybe_decrypt(self, payload: dict[str, Any]) -> dict[str, Any]:
        encrypted = payload.get("encrypt")
        if not encrypted:
            return payload

        key = self.config.optional_feishu_encrypt_key()
        if not key:
            raise WebhookError("Encrypted webhook payload received but FEISHU_ENCRYPT_KEY is not configured")

        raw = base64.b64decode(encrypted)
        iv = raw[:16]
        ciphertext = raw[16:]
        key_bytes = key.encode("utf-8")
        if len(key_bytes) not in {16, 24, 32}:
            key_bytes = key_bytes[:32].ljust(32, b"\0")

        cipher = Cipher(algorithms.AES(key_bytes), modes.CBC(iv), backend=default_backend())
        decryptor = cipher.decryptor()
        padded = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        plaintext = unpadder.update(padded) + unpadder.finalize()
        return json.loads(plaintext.decode("utf-8"))


class _WebhookHandler(BaseHTTPRequestHandler):
    processor: FeishuWebhookProcessor | None = None
    expected_path: str = "/feishu/webhook"

    def do_POST(self) -> None:  # noqa: N802
        if self.path != self.expected_path:
            logger.warning("Feishu webhook path mismatch: expected=%s actual=%s", self.expected_path, self.path)
            self._write_json(HTTPStatus.NOT_FOUND, {"code": 404, "msg": "not_found"})
            return

        content_length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(content_length)
        try:
            if self.processor is None:
                raise WebhookError("Webhook processor is not configured")
            response = self.processor.process(body)
            self._write_json(response.status_code, response.payload)
        except WebhookError as exc:
            self._write_json(HTTPStatus.BAD_REQUEST, {"code": 400, "msg": str(exc)})
        except Exception as exc:  # pragma: no cover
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


class FeishuWebhookServer:
    def __init__(self, workflow: WorkflowApplication) -> None:
        self.workflow = workflow
        self.processor = FeishuWebhookProcessor(workflow)

    def serve_forever(self) -> None:
        host = self.workflow.services.config.app.webhook_host
        port = self.workflow.services.config.app.webhook_port
        path = self.workflow.services.config.app.webhook_path
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
        handler = type("ConfiguredWebhookHandler", (_WebhookHandler,), {})
        handler.processor = self.processor
        handler.expected_path = path
        server = ThreadingHTTPServer((host, port), handler)
        print(f"Feishu webhook listening on http://{host}:{port}{path}")
        server.serve_forever()
