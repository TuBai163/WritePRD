from __future__ import annotations

import re

from writeprd.models import WorkflowEvent
from writeprd.utils import repair_text_encoding


class ReplyParser:
    _TRAILING_PUNCT_RE = re.compile(r"[，。；！？、\s:：]+$")
    _TASK_HINT_RE = re.compile(
        r"^(task\s*:|task_|task_id=|ask\s*:|status=|current_stage=|waiting_for_confirmation=)",
        re.IGNORECASE,
    )
    _LEADING_MARKER_RE = re.compile(r"^(?:[\s>*\-•\"'“”‘’]+|\(?\d+[.)、:：]\s*)+")
    _REPLY_WRAPPER_RE = re.compile(r"^(?:回复|答复|回应|reply)\s*[:：]\s*", re.IGNORECASE)

    def parse(self, text: str) -> WorkflowEvent:
        normalized_text = repair_text_encoding(text)
        meaningful_lines = [line for line in self._extract_meaningful_lines(normalized_text) if line]
        for line in meaningful_lines:
            event = self._parse_line(line)
            if event != WorkflowEvent.USER_UNKNOWN_REPLY:
                return event
        return WorkflowEvent.USER_UNKNOWN_REPLY

    def _extract_meaningful_lines(self, text: str) -> list[str]:
        lines = []
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if self._TASK_HINT_RE.match(line):
                continue
            lines.append(line)
        return lines or [text.strip()]

    def _parse_line(self, text: str) -> WorkflowEvent:
        normalized = self._normalize(text)
        if normalized in {"确认", "同意", "approve", "approved", "confirm", "confirmed", "ok"}:
            return WorkflowEvent.USER_APPROVED
        if self._starts_with_any(normalized, ("修改", "modify")):
            return WorkflowEvent.USER_MODIFIED
        if self._starts_with_any(normalized, ("补充", "supplement")):
            return WorkflowEvent.USER_SUPPLEMENTED
        if self._starts_with_any(normalized, ("重做", "redo")):
            return WorkflowEvent.USER_REDO_REQUESTED
        return WorkflowEvent.USER_UNKNOWN_REPLY

    def _normalize(self, text: str) -> str:
        value = repair_text_encoding(text.strip().lower())
        value = self._strip_leading_markers(value)
        return self._TRAILING_PUNCT_RE.sub("", value)

    def _strip_leading_markers(self, text: str) -> str:
        value = text
        previous = None
        while value and value != previous:
            previous = value
            value = self._REPLY_WRAPPER_RE.sub("", value)
            value = self._LEADING_MARKER_RE.sub("", value)
        return value.strip()

    def _starts_with_any(self, text: str, prefixes: tuple[str, ...]) -> bool:
        for prefix in prefixes:
            if text == prefix or text.startswith(prefix) or text.startswith(f"{prefix}:") or text.startswith(f"{prefix}："):
                return True
        return False
