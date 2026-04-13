from __future__ import annotations

from difflib import SequenceMatcher
from pathlib import Path
import re
from typing import Any, TYPE_CHECKING

from writeprd.feishu import FeishuError
from writeprd.models import (
    FeedbackEntry,
    OpenQuestion,
    ResearchFinding,
    TaskState,
    TaskStatus,
    WorkflowEvent,
    WorkflowStage,
    utc_now,
)
from writeprd.research import ResearchError
from writeprd.utils import is_garbled_text, repair_text_encoding

if TYPE_CHECKING:
    from writeprd.workflow import ApplicationServices


class WorkflowQuestionsMixin:
    USER_DECISION_HINTS: list[str]
    INTERNAL_IMPLEMENTATION_HINTS: list[str]
    SPECULATIVE_SCOPE_HINTS: list[str]
    REPLY_TASK_HINT_RE: re.Pattern[str]
    REPLY_WRAPPER_RE: re.Pattern[str]
    REPLY_SEGMENT_RE: re.Pattern[str]

    services: ApplicationServices
    message_task_index: dict[str, str]

    def _normalize_questions(self, stage: WorkflowStage, payload: list[dict[str, Any]], state: TaskState) -> list[OpenQuestion]:
        existing = len(state.metadata.get("open_questions", []))
        questions = []
        if stage == WorkflowStage.REQUIREMENT_UNDERSTANDING:
            return self._normalize_requirement_questions(payload, state, existing)
        for index, item in enumerate(payload, start=1):
            questions.append(
                OpenQuestion(
                    question_id=f"Q-{stage.value}-{existing + index:03d}",
                    stage=stage.value,
                    question=item["question"],
                    impact=item.get("impact", "Not specified"),
                    options=item.get("options", []),
                    default_assumption=item.get("default_assumption", ""),
                    blocking=bool(item.get("blocking", False)),
                )
            )
        return self._filter_questions(stage, questions, state, source="stage")

    def _normalize_requirement_questions(
        self,
        payload: list[dict[str, Any]],
        state: TaskState,
        existing_count: int,
    ) -> list[OpenQuestion]:
        accepted: list[OpenQuestion] = []
        history = [
            item
            for item in state.metadata.get("open_questions", [])
            if item.get("stage") == WorkflowStage.REQUIREMENT_UNDERSTANDING.value
        ]
        normalized_history = [self._normalize_question_text(item.get("question", "")) for item in history]
        feedback_history = state.metadata.get("feedback_history", [])
        resolution_cycles = state.metadata.get("question_resolution_cycles", {}).get(
            WorkflowStage.REQUIREMENT_UNDERSTANDING.value,
            0,
        )
        next_index = existing_count + 1

        for item in payload:
            question_text = item["question"]
            normalized = self._normalize_question_text(question_text)
            if not normalized:
                continue
            if self._question_matches_known(normalized, normalized_history):
                self._log(
                    state,
                    "open_question_deduped",
                    {
                        "question": question_text,
                        "stage": WorkflowStage.REQUIREMENT_UNDERSTANDING.value,
                        "source": "stage",
                    },
                )
                continue
            if resolution_cycles > 0 and self._feedback_covers_question(question_text, feedback_history, history):
                self._log(
                    state,
                    "open_question_covered_by_feedback",
                    {
                        "question": question_text,
                        "stage": WorkflowStage.REQUIREMENT_UNDERSTANDING.value,
                        "source": "stage",
                    },
                )
                normalized_history.append(normalized)
                continue

            question = OpenQuestion(
                question_id=f"Q-{WorkflowStage.REQUIREMENT_UNDERSTANDING.value}-{next_index:03d}",
                stage=WorkflowStage.REQUIREMENT_UNDERSTANDING.value,
                question=question_text,
                impact=item.get("impact", "Not specified"),
                options=item.get("options", []),
                default_assumption=item.get("default_assumption", ""),
                blocking=bool(item.get("blocking", True)),
            )
            accepted.append(question)
            normalized_history.append(normalized)
            next_index += 1
            self._log(
                state,
                "open_question_new",
                {
                    "question": question_text,
                    "stage": WorkflowStage.REQUIREMENT_UNDERSTANDING.value,
                    "source": "stage",
                },
            )
        return accepted

    def _filter_questions(
        self,
        stage: WorkflowStage | None,
        questions: list[OpenQuestion],
        state: TaskState,
        *,
        source: str,
    ) -> list[OpenQuestion]:
        if stage is None or not questions:
            return questions
        stage_name = stage.value
        history = [item for item in state.metadata.get("open_questions", []) if item.get("stage") == stage_name]
        normalized_history = [self._normalize_question_text(item.get("question", "")) for item in history]
        feedback_history = state.metadata.get("feedback_history", [])
        resolution_cycles = state.metadata.get("question_resolution_cycles", {}).get(stage_name, 0)
        accepted: list[OpenQuestion] = []

        for question in questions:
            question_text = question.question
            normalized = self._normalize_question_text(question_text)
            if not normalized:
                continue
            if self._question_matches_known(normalized, normalized_history):
                self._log(
                    state,
                    "open_question_deduped",
                    {"question": question_text, "stage": stage_name, "source": source},
                )
                continue
            if resolution_cycles > 0 and self._feedback_covers_question(question_text, feedback_history, history):
                self._log(
                    state,
                    "open_question_covered_by_feedback",
                    {"question": question_text, "stage": stage_name, "source": source},
                )
                normalized_history.append(normalized)
                continue
            accepted.append(question)
            normalized_history.append(normalized)
            self._log(
                state,
                "open_question_new",
                {"question": question_text, "stage": stage_name, "source": source},
            )
        return accepted

    def _triage_questions(
        self,
        stage: WorkflowStage | None,
        questions: list[OpenQuestion],
        state: TaskState,
        *,
        source: str,
        assume_prefiltered: bool = False,
    ) -> tuple[list[OpenQuestion], list[OpenQuestion]]:
        if stage is None or not questions:
            return questions, []
        filtered = questions if assume_prefiltered else self._filter_questions(stage, questions, state, source=source)
        if stage == WorkflowStage.REQUIREMENT_UNDERSTANDING:
            return filtered, []

        user_questions: list[OpenQuestion] = []
        research_questions: list[OpenQuestion] = []
        for item in filtered:
            route, reason = self._route_question(item, state)
            if route == "user":
                user_questions.append(item)
                continue
            if route == "research":
                research_questions.append(item)
                self._log(
                    state,
                    "open_question_routed_to_research",
                    {"question": item.question, "stage": stage.value, "source": source, "reason": reason},
                )
                continue
            self._log(
                state,
                "open_question_rejected",
                {"question": item.question, "stage": stage.value, "source": source, "reason": reason},
            )
        return user_questions, research_questions

    def _route_question(self, question: OpenQuestion, state: TaskState) -> tuple[str, str]:
        text = repair_text_encoding(question.question).strip()
        if not text:
            return "discard", "empty question"
        if self._question_is_internal_or_speculative(text):
            return "discard", "internal or speculative detail"
        if self._question_requires_user_decision(text, state):
            return "user", "requires product-owner decision"
        if self.services.research.is_researchable_question(text):
            return "research", "external fact or technical option"
        return "discard", "should be resolved by the agent or review"

    def _question_requires_user_decision(self, text: str, state: TaskState) -> bool:
        normalized = self._normalize_question_text(text)
        if not normalized:
            return False
        normalized_hints = [self._normalize_question_text(item) for item in self.USER_DECISION_HINTS]
        if any(hint and hint in normalized for hint in normalized_hints):
            return True
        if "support" in normalized and any(marker in normalized for marker in ("offline", "multiuser", "parentalcontrol")):
            return True
        requirement = self._normalize_question_text(str(state.metadata.get("initial_requirement", "")))
        if requirement and any(marker in normalized for marker in ("mvp", "must", "是否", "需不需要", "要不要")):
            return True
        return False

    def _question_is_internal_or_speculative(self, text: str) -> bool:
        lowered = repair_text_encoding(text).lower()
        if any(marker in lowered for marker in self.INTERNAL_IMPLEMENTATION_HINTS):
            return True
        if any(marker in lowered for marker in self.SPECULATIVE_SCOPE_HINTS):
            return True
        if "`" in text:
            return True
        return False

    def _maybe_research_questions(
        self,
        state: TaskState,
        stage: WorkflowStage | None,
        source: str,
        questions: list[OpenQuestion],
        task_dir: Path,
    ) -> bool:
        if stage is None or not questions:
            return False
        if not self.services.config.app.research_enabled:
            return False
        if self.services.config.app.research_trigger_mode != "blocked_question_only":
            self._record_research_skip(state, stage, source, "unsupported trigger mode")
            return False
        if stage == WorkflowStage.REQUIREMENT_UNDERSTANDING:
            self._record_research_skip(state, stage, source, "requirement stage is excluded from auto research")
            return False
        attempt_key = f"{stage.value}:{source}"
        attempts = state.metadata.setdefault("research_attempts", {})
        if attempts.get(attempt_key, 0) >= 1:
            self._record_research_skip(state, stage, source, "research attempt budget exhausted")
            return False
        try:
            findings = self.services.research.research(state, stage, source, questions, task_dir=task_dir)
        except ResearchError as exc:
            self._record_research_skip(state, stage, source, str(exc))
            return False
        except Exception as exc:
            self._record_research_skip(state, stage, source, f"unexpected research error: {exc}")
            return False
        attempts[attempt_key] = attempts.get(attempt_key, 0) + 1
        if not findings:
            self._record_research_skip(state, stage, source, "no usable research findings")
            return False
        self._store_research_findings(state, findings)
        self._log(
            state,
            "research_findings_recorded",
            {"stage": stage.value, "source": source, "count": len(findings)},
        )
        return True

    def _store_research_findings(self, state: TaskState, findings: list[ResearchFinding]) -> None:
        bucket = state.metadata.setdefault("research_findings", [])
        existing_keys = {
            (
                item.get("stage", ""),
                item.get("source", ""),
                item.get("query", ""),
            )
            for item in bucket
        }
        for item in findings:
            key = (item.stage, item.source, item.query)
            if key in existing_keys:
                continue
            bucket.append(item.model_dump(mode="json"))
            existing_keys.add(key)
        self._render_research_findings(state)

    def _record_research_skip(self, state: TaskState, stage: WorkflowStage, source: str, reason: str) -> None:
        bucket = state.metadata.setdefault("research_skipped_reasons", [])
        bucket.append(
            {
                "stage": stage.value,
                "source": source,
                "reason": reason,
                "recorded_at": utc_now().isoformat(),
            }
        )
        self._log(state, "research_skipped", {"stage": stage.value, "source": source, "reason": reason})

    def _render_research_findings(self, state: TaskState) -> None:
        rendered = self.services.templates.render(
            "research_findings.md.j2",
            findings=state.metadata.get("research_findings", []),
        )
        self.services.artifacts.write_text(
            self.services.artifacts.task_dir(state.task_id) / "research_findings.md",
            rendered,
        )

    def _partition_questions(self, questions: list[OpenQuestion]) -> tuple[list[OpenQuestion], list[OpenQuestion]]:
        blocking = [item for item in questions if item.blocking]
        pending = [item for item in questions if not item.blocking]
        return blocking, pending

    def _store_open_questions(self, state: TaskState, questions: list[OpenQuestion]) -> None:
        if not questions:
            return
        bucket = state.metadata.setdefault("open_questions", [])
        for item in questions:
            bucket.append(item.model_dump(mode="json"))
        self._render_open_questions(state)

    def _handle_open_questions(self, state: TaskState, questions: list[OpenQuestion]) -> bool:
        if not questions:
            return False
        blocking_questions, pending_questions = self._partition_questions(questions)
        self._store_open_questions(state, pending_questions)
        if not blocking_questions:
            return False
        self._block_on_questions(state, blocking_questions)
        return True

    def _block_on_questions(self, state: TaskState, questions: list[OpenQuestion]) -> None:
        self._store_open_questions(state, questions)
        state.blocked_from_state = state.status
        self._transition(state, TaskStatus.BLOCKED_BY_QUESTION, WorkflowEvent.OPEN_QUESTION_DETECTED, state.current_stage)
        try:
            question_context = self.services.feishu.send_question_notification(state, questions)
        except FeishuError as exc:
            self._fail(state, WorkflowEvent.CONFIRMATION_SEND_FAILED, str(exc))
            return
        state.waiting_for_confirmation = True
        state.confirmation_context = question_context
        self.message_task_index[question_context.message_id] = state.task_id
        self._write_state(state)
        self._log(state, "blocked_question_sent", {"message_id": question_context.message_id})

    def _render_open_questions(self, state: TaskState) -> None:
        rendered = self.services.templates.render(
            "open_questions.md.j2",
            questions=[item for item in state.metadata.get("open_questions", []) if item.get("status") == "OPEN"],
        )
        self.services.artifacts.write_text(self.services.artifacts.task_dir(state.task_id) / "open_questions.md", rendered)

    def _acknowledge_pending_questions_for_stage(self, state: TaskState) -> None:
        stage_name = state.current_stage.value if state.current_stage else None
        if not stage_name:
            return
        changed = False
        for item in state.metadata.get("open_questions", []):
            if item.get("stage") != stage_name or item.get("status") != "OPEN":
                continue
            if bool(item.get("blocking", False)):
                continue
            item["status"] = "ACKNOWLEDGED"
            item["answered_at"] = utc_now().isoformat()
            item["updated_at"] = utc_now().isoformat()
            changed = True
        if changed:
            self._render_open_questions(state)

    def _normalize_question_text(self, text: str) -> str:
        value = text.strip().lower()
        value = re.sub(r"^[\W_]*(q[-_\s]?\d+|question\s*\d+|[0-9]+[.、:])[\W_]*", "", value)
        value = re.sub(r"[\s\u3000]+", "", value)
        value = re.sub(r"[，。；！？、:,.!?/\\()（）\"'`]+", "", value)
        return value

    def _append_feedback_entry(self, state: TaskState, text: str) -> None:
        state.metadata.setdefault("feedback_history", []).append(FeedbackEntry(text=text).model_dump(mode="json"))

    def _is_valid_feedback(self, text: str) -> bool:
        normalized = repair_text_encoding(text).strip()
        return len(normalized) >= 2 and not is_garbled_text(normalized)

    def _split_numbered_reply(self, text: str) -> list[str]:
        meaningful_lines = []
        for raw_line in repair_text_encoding(text).splitlines():
            line = raw_line.strip()
            if not line or self.REPLY_TASK_HINT_RE.match(line):
                continue
            meaningful_lines.append(line)
        cleaned = "\n".join(meaningful_lines).strip()
        cleaned = self.REPLY_WRAPPER_RE.sub("", cleaned)
        if not cleaned:
            return []
        parts = self.REPLY_SEGMENT_RE.split(cleaned)
        if len(parts) < 3:
            return [cleaned]
        segments: list[str] = []
        for index in range(1, len(parts) - 1, 2):
            segment = self.REPLY_WRAPPER_RE.sub("", parts[index + 1].strip())
            if segment:
                segments.append(segment)
        return segments or [cleaned]

    def _recent_valid_feedback_texts(self, state: TaskState, limit: int) -> list[str]:
        collected: list[str] = []
        seen: set[str] = set()
        for item in reversed(state.metadata.get("feedback_history", [])):
            text = repair_text_encoding(str(item.get("text", ""))).strip()
            if not text or is_garbled_text(text) or text in seen:
                continue
            seen.add(text)
            collected.append(text)
            if len(collected) >= limit:
                break
        return list(reversed(collected))

    def _question_matches_known(self, normalized: str, known: list[str]) -> bool:
        for existing in known:
            if not existing:
                continue
            if normalized == existing:
                return True
            if SequenceMatcher(None, normalized, existing).ratio() >= 0.82:
                return True
        return False

    def _feedback_covers_question(
        self,
        question_text: str,
        feedback_history: list[dict[str, Any]],
        historical_questions: list[dict[str, Any]],
    ) -> bool:
        normalized_question = self._normalize_question_text(question_text)
        combined_feedback = "\n".join(str(item.get("text", "")) for item in feedback_history)
        normalized_feedback = self._normalize_question_text(combined_feedback)
        if not normalized_feedback:
            return False
        if self._question_keywords_covered(normalized_question, normalized_feedback):
            return True
        for item in historical_questions:
            if item.get("status") != "ANSWERED":
                continue
            historical_question = self._normalize_question_text(item.get("question", ""))
            if not historical_question:
                continue
            if SequenceMatcher(None, normalized_question, historical_question).ratio() >= 0.72:
                return True
        return False

    def _question_keywords_covered(self, normalized_question: str, normalized_feedback: str) -> bool:
        tokens = set(re.findall(r"[a-z0-9]{3,}", normalized_question))
        cjk_runs = re.findall(r"[\u4e00-\u9fff]{4,}", normalized_question)
        for run in cjk_runs:
            for size in range(4, min(len(run), 8) + 1):
                for index in range(0, len(run) - size + 1):
                    tokens.add(run[index : index + size])
        matched = [token for token in tokens if token in normalized_feedback]
        return len(matched) >= 1
