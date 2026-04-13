from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx

from writeprd.config import ConfigBundle
from writeprd.models import ConfirmationContext, ConfirmationMode, OpenQuestion, TaskState


class FeishuError(RuntimeError):
    pass


class FeishuSender:
    def __init__(self, config: ConfigBundle) -> None:
        self.config = config
        self.client = httpx.Client(timeout=20)

    def _validate(self) -> None:
        if self.config.feishu.app_id == "your_app_id" or self.config.feishu.receive_id == "your_receive_id":
            raise FeishuError("Feishu config still contains placeholder values")
        self.config.feishu_app_secret()

    def _get_tenant_token(self) -> str:
        self._validate()
        url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
        payload = {
            "app_id": self.config.feishu.app_id,
            "app_secret": self.config.feishu_app_secret(),
        }
        try:
            response = self.client.post(url, json=payload)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise FeishuError(f"Failed to request tenant token: {exc}") from exc
        body = response.json()
        token = body.get("tenant_access_token")
        if not token:
            raise FeishuError(f"Failed to obtain tenant access token: {body}")
        return token

    def send_confirmation(
        self,
        state: TaskState,
        summary: str,
        risks: list[str],
        review_issues: list[str],
        pending_questions: list[str],
    ) -> ConfirmationContext:
        stage_name = state.current_stage.value if state.current_stage else state.status.value
        message = "\n".join(
            [
                f"Task: {state.task_id}",
                f"Stage: {stage_name}",
                f"Summary: {summary}",
                "",
                "Risks:",
                *self._bullet_lines(risks),
                "",
                "Review Notes:",
                *self._bullet_lines(review_issues),
                "",
                "Decisions Needed From User:",
                *self._bullet_lines(pending_questions),
                "",
                "Reply examples: confirm / modify: ... / supplement: ... / redo: ...",
                "If webhook reply is unavailable, use the local CLI to sync the reply.",
            ]
        )
        message_id = self._send_text_message(message)
        return ConfirmationContext(
            stage=stage_name,
            message_id=message_id,
            mode=ConfirmationMode.PUBLIC_WEBHOOK,
            sent_at=datetime.now(timezone.utc),
        )

    def send_question_notification(self, state: TaskState, questions: list[OpenQuestion]) -> ConfirmationContext:
        lines = [
            f"Task: {state.task_id}",
            f"Stage: {state.current_stage.value if state.current_stage else state.status.value}",
            "The workflow is blocked on user decisions. Please answer the items below.",
            "",
            "Questions:",
        ]
        for index, question in enumerate(questions, start=1):
            lines.append(f"{index}. {question.question}")
            lines.append(f"   Impact: {question.impact}")
            if question.options:
                lines.append(f"   Options: {'; '.join(question.options)}")
            if question.default_assumption:
                lines.append(f"   Default assumption: {question.default_assumption}")
        lines.extend(
            [
                "",
                "Reply examples: supplement: ... / modify: ... / confirm",
            ]
        )
        message_id = self._send_text_message("\n".join(lines))
        return ConfirmationContext(
            stage=state.current_stage.value if state.current_stage else state.status.value,
            message_id=message_id,
            mode=ConfirmationMode.PUBLIC_WEBHOOK,
            sent_at=datetime.now(timezone.utc),
        )

    def send_status_update(self, state: TaskState, text: str) -> str:
        stage_name = state.current_stage.value if state.current_stage else state.status.value
        message = (
            f"Task: {state.task_id}\n"
            f"Stage: {stage_name}\n"
            f"Status: {state.status.value}\n"
            f"Update: {text}"
        )
        return self._send_text_message(message)

    def _bullet_lines(self, items: list[str]) -> list[str]:
        if not items:
            return ["- none"]
        return [f"- {item}" for item in items]

    def _send_text_message(self, text: str) -> str:
        token = self._get_tenant_token()
        url = f"https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type={self.config.feishu.receive_id_type}"
        payload = {
            "receive_id": self.config.feishu.receive_id,
            "msg_type": "text",
            "content": json.dumps({"text": text}, ensure_ascii=False),
        }
        try:
            response = self.client.post(url, headers={"Authorization": f"Bearer {token}"}, json=payload)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise FeishuError(f"Failed to send Feishu message: {exc}") from exc
        body = response.json()
        message_id = body.get("data", {}).get("message_id")
        if not message_id:
            raise FeishuError(f"Failed to send Feishu message: {body}")
        return message_id
