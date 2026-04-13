from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from writeprd.artifacts import ArtifactManager
from writeprd.config import ConfigBundle, load_config
from writeprd.context import ContextBuilder
from writeprd.feishu import FeishuError, FeishuSender
from writeprd.llm import LLMGateway
from writeprd.models import (
    FeedbackEntry,
    GenerationMode,
    OpenQuestion,
    ReviewOutcome,
    ReviewResult,
    ReviewType,
    StageLLMOutput,
    StageResult,
    StageRevisionRequest,
    StageSnapshot,
    StageSummary,
    TaskMetadata,
    TaskState,
    TaskStatus,
    WorkflowEvent,
    WorkflowStage,
    utc_now,
)
from writeprd.prompting import PromptManager, TemplateManager
from writeprd.prd_service import PRDService
from writeprd.research import ResearchEngine
from writeprd.replies import ReplyParser
from writeprd.review import ConsistencyChecker, ReviewEngine
from writeprd.stage_catalog import (
    EXECUTION_STATUS_TO_STAGE,
    STAGE_DEFINITIONS,
    WAITING_STATUS_TO_STAGE,
    StageDefinition,
)
from writeprd.utils import is_garbled_text, make_task_id, repair_text_encoding, split_markdown_sections
from writeprd.workflow_generation import WorkflowGenerationMixin
from writeprd.workflow_questions import WorkflowQuestionsMixin
from writeprd.workflow_validation import WorkflowValidationMixin


class WorkflowError(RuntimeError):
    pass


class RetryableWorkflowError(WorkflowError):
    pass


@dataclass
class ApplicationServices:
    config: ConfigBundle
    artifacts: ArtifactManager
    prompts: PromptManager
    templates: TemplateManager
    context_builder: ContextBuilder
    llm: LLMGateway
    review: ReviewEngine
    consistency: ConsistencyChecker
    feishu: FeishuSender
    research: ResearchEngine
    replies: ReplyParser
    prds: PRDService


@dataclass(frozen=True)
class IncomingMessageRoute:
    task_id: str | None
    route_type: str


def build_application(root: Path | None = None) -> "WorkflowApplication":
    config = load_config(root)
    artifacts = ArtifactManager(config)
    prompts = PromptManager(config)
    templates = TemplateManager(config)
    context_builder = ContextBuilder(config, artifacts)
    llm = LLMGateway(config)
    review = ReviewEngine(prompts, llm, context_builder, config.runs_dir)
    research = ResearchEngine(config, prompts, llm)
    prds = PRDService(config, artifacts, prompts, llm)
    services = ApplicationServices(
        config=config,
        artifacts=artifacts,
        prompts=prompts,
        templates=templates,
        context_builder=context_builder,
        llm=llm,
        review=review,
        consistency=ConsistencyChecker(),
        feishu=FeishuSender(config),
        research=research,
        replies=ReplyParser(),
        prds=prds,
    )
    return WorkflowApplication(services)


class WorkflowApplication(WorkflowValidationMixin, WorkflowGenerationMixin, WorkflowQuestionsMixin):
    REPLY_TASK_HINT_RE = re.compile(
        r"^(task\s*:|task_|task_id=|status=|current_stage=|waiting_for_confirmation=)",
        re.IGNORECASE,
    )
    REPLY_WRAPPER_RE = re.compile(r"^(?:回复|答复|回应|reply|补充|修改|重做|redo)\s*[:：]\s*", re.IGNORECASE)
    REPLY_SEGMENT_RE = re.compile(r"(?:^|\n)\s*(\d+)\s*[.)、:：]\s*")

    USER_DECISION_HINTS = (
        "budget",
        "pricing",
        "target market",
        "target user",
        "mvp scope",
        "offline",
        "battery life",
        "form factor",
        "compliance boundary",
        "whether to support",
        "must support",
        "should support",
        "目标用户",
        "目标市场",
        "预算",
        "定价",
        "成本上限",
        "是否必须",
        "是否需要支持",
        "需不需要支持",
        "要不要支持",
        "mvp范围",
        "离线",
        "续航",
        "电池",
        "形态",
        "尺寸",
        "合规边界",
        "数据保留",
        "家长控制",
        "多用户",
    )
    INTERNAL_IMPLEMENTATION_HINTS = (
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        "context_builder",
        "orchestrator",
        "round_manager",
        "scheduler",
        "交互逻辑",
        "代码结构",
        "内部模块",
        "内部实现",
        "实现细节",
        "数据流转",
    )
    SPECULATIVE_SCOPE_HINTS = (
        "if any",
        "if applicable",
        "if it exists",
        "如果存在",
        "如有",
        "是否存在",
    )

    def __init__(self, services: ApplicationServices) -> None:
        self.services = services
        self.message_task_index: dict[str, str] = {}

    def create_task(
        self,
        initial_requirement: str,
        title: str | None = None,
        reference_documents: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> TaskState:
        initial_requirement = repair_text_encoding(initial_requirement)
        normalized_title = repair_text_encoding(title) if title else None
        task_id = make_task_id()
        task_dir = self.services.artifacts.ensure_task_dir(task_id)
        task_metadata = TaskMetadata(
            initial_requirement=initial_requirement,
            reference_documents=reference_documents or [],
        )
        if metadata:
            task_metadata.update(metadata)
        state = TaskState(
            task_id=task_id,
            title=normalized_title or initial_requirement[:40] or task_id,
            status=TaskStatus.INIT,
            metadata=task_metadata,
        )
        self._write_state(state)
        self.services.artifacts.write_text(task_dir / "open_questions.md", "当前无待确认问题。\n")
        self.services.artifacts.write_text(task_dir / "decision_log.md", "当前无决策权衡记录。\n")
        self.services.artifacts.write_text(task_dir / "quality_report.md", "当前无质量检查记录。\n")
        self.services.artifacts.write_text(task_dir / "stage_summaries.md", "当前无阶段摘要。\n")
        self.services.artifacts.write_text(task_dir / "research_findings.md", "No research findings recorded.\n")
        self._write_reference_documents(task_dir, state.metadata.get("reference_documents", []))
        self._log(state, "task_created", {"title": state.title})
        self._transition(
            state,
            TaskStatus.UNDERSTANDING_REQUIREMENT,
            WorkflowEvent.TASK_STARTED,
            WorkflowStage.REQUIREMENT_UNDERSTANDING,
        )
        return state

    def run(
        self,
        initial_requirement: str,
        title: str | None = None,
        reference_documents: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> TaskState:
        state = self.create_task(
            initial_requirement,
            title=title,
            reference_documents=reference_documents,
            metadata=metadata,
        )
        return self.resume(state.task_id)

    def resume(self, task_id: str) -> TaskState:
        state = self.load_state(task_id)
        iterations = 0
        while iterations < self.services.config.app.max_auto_iterations:
            if state.status in {
                TaskStatus.WAITING_CONFIRM_SOLUTION,
                TaskStatus.WAITING_CONFIRM_ROADMAP,
                TaskStatus.WAITING_CONFIRM_MODULES,
                TaskStatus.WAITING_CONFIRM_FUNCTIONS,
                TaskStatus.WAITING_CONFIRM_FINAL_PRD,
                TaskStatus.BLOCKED_BY_QUESTION,
                TaskStatus.PAUSED,
                TaskStatus.COMPLETED,
                TaskStatus.FAILED,
            }:
                return state
            previous = (state.status, state.last_event)
            state = self._step(state)
            if (state.status, state.last_event) == previous and state.status not in {TaskStatus.REQUIREMENT_READY}:
                break
            iterations += 1
        self._write_state(state)
        return state

    def cancel(self, task_id: str) -> TaskState:
        state = self.load_state(task_id)
        if state.status in {TaskStatus.COMPLETED, TaskStatus.FAILED}:
            return state
        state.paused_from_state = state.status
        if state.confirmation_context:
            self.message_task_index.pop(state.confirmation_context.message_id, None)
        self._transition(state, TaskStatus.PAUSED, WorkflowEvent.TASK_PAUSED, state.current_stage)
        return state

    def _reply_auto_resume_enabled(self) -> bool:
        configured = self.services.config.app.reply_auto_resume
        if configured is not None:
            return configured
        return self.services.config.app.webhook_auto_resume

    def _maybe_resume_after_reply(self, state: TaskState, auto_resume: bool | None) -> TaskState:
        enabled = self._reply_auto_resume_enabled() if auto_resume is None else auto_resume
        if not enabled:
            return state
        if state.status in {
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.WAITING_CONFIRM_SOLUTION,
            TaskStatus.WAITING_CONFIRM_ROADMAP,
            TaskStatus.WAITING_CONFIRM_MODULES,
            TaskStatus.WAITING_CONFIRM_FUNCTIONS,
            TaskStatus.WAITING_CONFIRM_FINAL_PRD,
            TaskStatus.BLOCKED_BY_QUESTION,
            TaskStatus.PAUSED,
        }:
            return state
        return self.resume(state.task_id)

    def reply(self, task_id: str, text: str, auto_resume: bool | None = None) -> TaskState:
        text = repair_text_encoding(text)
        state = self.load_state(task_id)
        self._log(state, "reply_received", {"text": text, "status": state.status.value})
        if state.status == TaskStatus.BLOCKED_BY_QUESTION:
            event = self.services.replies.parse(text)
            if event == WorkflowEvent.USER_UNKNOWN_REPLY:
                self._log(state, "reply_unknown_format", {"text": text})
                self._transition(state, state.status, WorkflowEvent.USER_UNKNOWN_REPLY, state.current_stage)
                return state
            if event not in {WorkflowEvent.USER_MODIFIED, WorkflowEvent.USER_SUPPLEMENTED}:
                self._log(
                    state,
                    "reply_recognized_but_invalid_for_blocked_question",
                    {"text": text, "recognized_event": event.value},
                )
                self._transition(state, state.status, event, state.current_stage)
                return state
            if not self._is_valid_feedback(text):
                self._log(state, "feedback_garbled_skipped", {"text": text[:100]})
                self._transition(state, state.status, WorkflowEvent.USER_UNKNOWN_REPLY, state.current_stage)
                return state
            open_items = [item for item in state.metadata.get("open_questions", []) if item["status"] == "OPEN"]
            segments = self._split_numbered_reply(text)
            if len(segments) == len(open_items):
                for segment in segments:
                    self._append_feedback_entry(state, segment)
            else:
                self._append_feedback_entry(state, text)
            for index, item in enumerate(open_items):
                item["status"] = "ANSWERED"
                item["answered_at"] = utc_now().isoformat()
                item["updated_at"] = utc_now().isoformat()
                item["resolved_by_feedback"] = segments[index] if len(segments) == len(open_items) else text
                item["resolution_kind"] = "feedback"
            cycles = state.metadata.setdefault("question_resolution_cycles", {})
            stage_key = state.current_stage.value if state.current_stage else "unknown"
            cycles[stage_key] = cycles.get(stage_key, 0) + 1
            if state.blocked_from_state is None:
                raise WorkflowError("Blocked task is missing blocked_from_state")
            resume_status = self._resume_status_from_blocked_state(state.blocked_from_state, state.current_stage)
            if state.current_stage and self._stage_supports_incremental_revision(state.current_stage):
                self._prepare_stage_revision_request(
                    state,
                    stage=state.current_stage,
                    event=event,
                    feedback_text=text,
                    answered_questions=[item["question"] for item in open_items],
                    force_full_regeneration=False,
                )
            self._render_open_questions(state)
            self._transition(state, resume_status, WorkflowEvent.QUESTION_RESOLVED, state.current_stage)
            self._send_status_update(
                state,
                "Open questions were answered. The workflow has resumed and will regenerate the current stage.",
            )
            return self._maybe_resume_after_reply(state, auto_resume)
        if state.status not in WAITING_STATUS_TO_STAGE:
            raise WorkflowError(f"Task {task_id} is not waiting for reply input")
        event = self.services.replies.parse(text)
        if event in {WorkflowEvent.USER_MODIFIED, WorkflowEvent.USER_SUPPLEMENTED, WorkflowEvent.USER_REDO_REQUESTED}:
            if not self._is_valid_feedback(text):
                self._log(state, "feedback_garbled_skipped", {"text": text[:100]})
                self._transition(state, state.status, WorkflowEvent.USER_UNKNOWN_REPLY, state.current_stage)
                return state
            self._append_feedback_entry(state, text)
        if event == WorkflowEvent.USER_APPROVED:
            self._acknowledge_pending_questions_for_stage(state)
            next_status = self._approved_next_status(state.status)
            next_stage = EXECUTION_STATUS_TO_STAGE.get(next_status, state.current_stage)
            state.metadata["pending_stage_revision"] = None
            self._transition(state, next_status, event, next_stage)
        elif event in {WorkflowEvent.USER_MODIFIED, WorkflowEvent.USER_SUPPLEMENTED, WorkflowEvent.USER_REDO_REQUESTED}:
            stage = WAITING_STATUS_TO_STAGE[state.status]
            self._prepare_stage_revision_request(
                state,
                stage=stage,
                event=event,
                feedback_text=text,
                answered_questions=self._collect_stage_open_question_texts(state, stage),
                force_full_regeneration=event == WorkflowEvent.USER_REDO_REQUESTED,
            )
            self._transition(state, STAGE_DEFINITIONS[stage].execution_status, event, stage)
        else:
            self._transition(state, state.status, event, state.current_stage)
        return self._maybe_resume_after_reply(state, auto_resume)

    def load_state(self, task_id: str) -> TaskState:
        payload = self.services.artifacts.read_json(self.services.artifacts.task_dir(task_id) / "state.json")
        if not payload:
            raise WorkflowError(f"Task not found: {task_id}")
        return TaskState.model_validate(payload)

    def _stage_supports_incremental_revision(self, stage: WorkflowStage | None) -> bool:
        if stage is None:
            return False
        definition = STAGE_DEFINITIONS.get(stage)
        return bool(definition and definition.generation_mode == GenerationMode.RECURSIVE_SECTION)

    def _collect_stage_open_question_texts(self, state: TaskState, stage: WorkflowStage) -> list[str]:
        texts: list[str] = []
        for item in state.metadata.get("open_questions", []):
            if item.get("stage") != stage.value or item.get("status") != "OPEN":
                continue
            question = repair_text_encoding(str(item.get("question", ""))).strip()
            if question:
                texts.append(question)
        return texts

    def _prepare_stage_revision_request(
        self,
        state: TaskState,
        *,
        stage: WorkflowStage,
        event: WorkflowEvent,
        feedback_text: str,
        answered_questions: list[str],
        force_full_regeneration: bool,
    ) -> None:
        if not self._stage_supports_incremental_revision(stage):
            return
        snapshot = self._load_stage_snapshot(state, stage)
        request = StageRevisionRequest(
            stage=stage.value,
            event=event.value,
            feedback_text=feedback_text,
            answered_open_questions=answered_questions,
            affected_sections=[],
            requires_full_regeneration=force_full_regeneration or snapshot is None,
        )
        if snapshot and not request.requires_full_regeneration:
            request.affected_sections = self._resolve_affected_sections(snapshot, request)
        state.metadata["pending_stage_revision"] = request.model_dump(mode="json")

    def logs(self, task_id: str) -> str:
        return self.services.artifacts.read_text(self.services.artifacts.task_dir(task_id) / "runtime_log.jsonl")

    def find_task_for_incoming_message(self, reply_to_ids: list[str]) -> IncomingMessageRoute:
        for message_id in reply_to_ids:
            if message_id in self.message_task_index:
                return IncomingMessageRoute(task_id=self.message_task_index[message_id], route_type="memory_message_id")
        waiting_states: list[TaskState] = []
        for path in self.services.artifacts.task_state_paths():
            payload = self.services.artifacts.read_json(path)
            if not payload:
                continue
            state = TaskState.model_validate(payload)
            if not self._status_accepts_reply(state.status) or not state.confirmation_context:
                continue
            waiting_states.append(state)
            self.message_task_index[state.confirmation_context.message_id] = state.task_id
            if state.confirmation_context.message_id in reply_to_ids:
                return IncomingMessageRoute(task_id=state.task_id, route_type="persisted_message_id")
        if len(waiting_states) == 1:
            return IncomingMessageRoute(task_id=waiting_states[0].task_id, route_type="single_waiting_task_fallback")
        if not waiting_states:
            return IncomingMessageRoute(task_id=None, route_type="no_waiting_tasks")
        return IncomingMessageRoute(task_id=None, route_type="ambiguous_waiting_tasks")

    # ---- State machine ---------------------------------------------------

    def _step(self, state: TaskState) -> TaskState:
        if state.status == TaskStatus.REQUIREMENT_READY:
            self._transition(
                state,
                TaskStatus.DESIGNING_SOLUTION,
                WorkflowEvent.STAGE_EXECUTION_SUCCEEDED,
                WorkflowStage.SOLUTION_DESIGN,
            )
            return state
        if state.status in EXECUTION_STATUS_TO_STAGE:
            stage = EXECUTION_STATUS_TO_STAGE[state.status]
            state.current_stage = stage
            consistency_error = self._check_consistency(state)
            if consistency_error:
                self._fail(state, WorkflowEvent.CONSISTENCY_ERROR, consistency_error)
                return state
            return self._execute_stage(state, stage)
        return state

    def _execute_stage(self, state: TaskState, stage: WorkflowStage) -> TaskState:
        definition = STAGE_DEFINITIONS[stage]
        task_dir = self.services.artifacts.ensure_task_dir(state.task_id)
        state.metadata.setdefault("stage_validation_warnings", {})[stage.value] = []
        while True:
            try:
                if definition.generation_mode == GenerationMode.RECURSIVE_SECTION:
                    raw, prompt_versions, root_questions = self._generate_recursive_stage(state, definition, task_dir)
                    state.prompt_versions.update(prompt_versions)
                    if root_questions:
                        self._block_on_questions(state, root_questions)
                        return state
                else:
                    raw, prompt_hash = self._generate_single_pass_stage(state, definition, task_dir)
                    state.prompt_versions[definition.prompt_name] = prompt_hash
            except Exception as exc:
                self._fail(state, WorkflowEvent.STAGE_EXECUTION_FAILED, str(exc))
                return state

            open_questions = self._normalize_questions(stage, raw.open_questions, state)
            open_questions, research_questions = self._triage_questions(
                stage,
                open_questions,
                state,
                source="stage",
            )
            if research_questions and self._maybe_research_questions(
                state,
                stage,
                "stage",
                research_questions,
                task_dir,
            ):
                continue
            break

        facts = self._extract_facts(state)
        artifact_path = task_dir / definition.artifact_filename
        rendered = self.services.templates.render(
            "stage.md.j2",
            title=raw.title,
            summary=raw.summary,
            content=raw.content,
            facts=facts,
            assumptions=raw.assumptions,
            risks=raw.risks,
            open_questions=open_questions,
        )
        self.services.artifacts.write_text(artifact_path, rendered)
        stage_result = StageResult(
            stage=stage.value,
            title=raw.title,
            artifact_path=str(artifact_path),
            summary=raw.summary,
            content=raw.content,
            confirmed_facts=facts,
            assumptions=raw.assumptions,
            risks=raw.risks,
            open_questions=open_questions,
        )
        if definition.generation_mode == GenerationMode.RECURSIVE_SECTION:
            self._record_stage_snapshot(state, stage_result)
            self._commit_stage_revision_request(state, stage)
        self._record_stage_summary(state, stage_result)
        self._log(state, "stage_written", {"stage": stage.value, "artifact": str(artifact_path)})
        if self._handle_open_questions(state, open_questions):
            return state
        if stage == WorkflowStage.REQUIREMENT_UNDERSTANDING:
            self._transition(state, TaskStatus.REQUIREMENT_READY, WorkflowEvent.STAGE_EXECUTION_SUCCEEDED, stage)
            return state
        return self._review_and_confirm(state, definition, rendered, raw.summary, raw.risks)

    # ---- Review and confirmation -----------------------------------------

    def _review_and_confirm(
        self,
        state: TaskState,
        definition: StageDefinition,
        artifact_text: str,
        summary: str,
        risks: list[str],
    ) -> TaskState:
        task_dir = self.services.artifacts.task_dir(state.task_id)
        try:
            tradeoff = self._run_review_with_research(state, artifact_text, ReviewType.TRADEOFF, task_dir)
        except Exception as exc:
            self._fail(state, WorkflowEvent.TRADEOFF_FAILED, str(exc))
            return state
        self._append_review(state, tradeoff)
        if self._handle_open_questions(state, tradeoff.open_questions):
            return state
        self._transition(state, definition.tradeoff_done_status, WorkflowEvent.TRADEOFF_SUCCEEDED, state.current_stage)

        try:
            quality = self._run_review_with_research(state, artifact_text, ReviewType.QUALITY, task_dir)
        except Exception as exc:
            self._fail(state, WorkflowEvent.QUALITY_CHECK_FAILED, str(exc))
            return state
        self._append_review(state, quality)
        if self._handle_open_questions(state, quality.open_questions):
            return state
        if quality.result == ReviewOutcome.FAIL:
            qc_feedback_parts = []
            if quality.issues:
                qc_feedback_parts.append("QC issues: " + "; ".join(quality.issues))
            if quality.recommendations:
                qc_feedback_parts.append("QC recommendations: " + "; ".join(quality.recommendations))
            qc_feedback = " | ".join(qc_feedback_parts) if qc_feedback_parts else "Quality check failed"
            self._prepare_stage_revision_request(
                state,
                stage=definition.stage,
                event=WorkflowEvent.QUALITY_CHECK_FAILED,
                feedback_text=qc_feedback,
                answered_questions=[],
                force_full_regeneration=False,
            )
            self._transition(state, definition.execution_status, WorkflowEvent.QUALITY_CHECK_FAILED, state.current_stage)
            return state
        qc_event = WorkflowEvent.QUALITY_CHECK_PASSED if quality.result == ReviewOutcome.PASS else WorkflowEvent.QUALITY_CHECK_PASSED_WITH_RISK
        self._transition(state, definition.qc_done_status, qc_event, state.current_stage)

        pending_confirmations = [
            item["question"]
            for item in state.metadata.get("open_questions", [])
            if item.get("stage") == state.current_stage.value and item.get("status") == "OPEN"
        ]

        try:
            confirmation = self.services.feishu.send_confirmation(
                state,
                summary=summary,
                risks=risks,
                review_issues=tradeoff.issues + quality.issues,
                pending_questions=pending_confirmations,
            )
        except FeishuError as exc:
            self._fail(state, WorkflowEvent.CONFIRMATION_SEND_FAILED, str(exc))
            return state
        state.waiting_for_confirmation = True
        state.confirmation_context = confirmation
        self.message_task_index[confirmation.message_id] = state.task_id
        self._transition(state, definition.waiting_status, WorkflowEvent.CONFIRMATION_SENT, state.current_stage)
        return state

    def _run_review_with_research(
        self,
        state: TaskState,
        artifact_text: str,
        review_type: ReviewType,
        task_dir: Path,
    ) -> ReviewResult:
        result, _prompt_hash = self.services.review.review(review_type, state, artifact_text)
        if result.open_questions:
            triaged, research_questions = self._triage_questions(
                state.current_stage,
                result.open_questions,
                state,
                source=f"review_{review_type.value}",
            )
            if research_questions and self._maybe_research_questions(
                state,
                state.current_stage,
                f"review_{review_type.value}",
                research_questions,
                task_dir,
            ):
                result, _prompt_hash = self.services.review.review(review_type, state, artifact_text)
                if result.open_questions:
                    triaged, _ = self._triage_questions(
                        state.current_stage,
                        result.open_questions,
                        state,
                        source=f"review_{review_type.value}",
                    )
                    result.open_questions = triaged
                return result
            result.open_questions = triaged
        return result

    def _extract_facts(self, state: TaskState) -> list[str]:
        facts: list[str] = []
        for item in state.metadata.get("feedback_history", []):
            text = repair_text_encoding(str(item.get("text", ""))).strip()
            if text and not is_garbled_text(text):
                facts.append(text)
        return facts

    # ---- Stage snapshots and revisions -----------------------------------

    def _record_stage_summary(self, state: TaskState, result: StageResult) -> None:
        summaries = state.metadata.setdefault("stage_summaries", [])
        entry = StageSummary(
            stage=result.stage,
            status=state.status.value,
            summary=result.summary,
            assumptions=result.assumptions,
            risks=result.risks,
        ).model_dump(mode="json")
        for index, existing in enumerate(summaries):
            if existing.get("stage") == result.stage:
                summaries[index] = entry
                break
        else:
            summaries.append(entry)
        rendered = self.services.templates.render("stage_summary.md.j2", summaries=summaries)
        self.services.artifacts.write_text(self.services.artifacts.task_dir(state.task_id) / "stage_summaries.md", rendered)

    def _record_stage_snapshot(self, state: TaskState, result: StageResult) -> None:
        stage_name = result.stage
        snapshots = state.metadata.setdefault("stage_snapshots", {})
        existing = snapshots.get(stage_name)
        previous_revision = 0
        if existing:
            try:
                previous_revision = StageSnapshot.model_validate(existing).revision_number
            except Exception:
                previous_revision = int(existing.get("revision_number", 0) or 0)
        requirements = state.metadata.get("stage_section_requirements", {}).get(stage_name, [])
        section_contents = {
            item["heading"]: f"## {item['heading']}\n\n{item['content']}".strip()
            for item in split_markdown_sections(result.content, heading_level=2)
            if item.get("heading")
        }
        snapshot = StageSnapshot(
            stage=stage_name,
            artifact_path=result.artifact_path,
            title=result.title,
            summary=result.summary,
            assumptions=result.assumptions,
            risks=result.risks,
            root_sections=[item.get("heading", "") for item in requirements if item.get("heading")],
            section_requirements=requirements,
            section_contents=section_contents,
            revision_number=previous_revision + 1,
        )
        snapshots[stage_name] = snapshot.model_dump(mode="json")

    def _load_stage_snapshot(self, state: TaskState, stage: WorkflowStage) -> StageSnapshot | None:
        payload = state.metadata.get("stage_snapshots", {}).get(stage.value)
        if not payload:
            return None
        try:
            return StageSnapshot.model_validate(payload)
        except Exception:
            return None

    def _load_pending_stage_revision(self, state: TaskState, stage: WorkflowStage) -> StageRevisionRequest | None:
        payload = state.metadata.get("pending_stage_revision")
        if not payload or payload.get("stage") != stage.value:
            return None
        try:
            return StageRevisionRequest.model_validate(payload)
        except Exception:
            return None

    def _commit_stage_revision_request(self, state: TaskState, stage: WorkflowStage) -> None:
        request = self._load_pending_stage_revision(state, stage)
        if not request:
            return
        history = state.metadata.setdefault("stage_revision_history", [])
        history.append(request.model_dump(mode="json"))
        state.metadata["pending_stage_revision"] = None

    def _resolve_affected_sections(
        self,
        snapshot: StageSnapshot,
        revision_request: StageRevisionRequest,
    ) -> list[str]:
        if not snapshot.section_requirements:
            return list(snapshot.root_sections)
        signals = [revision_request.feedback_text, *revision_request.answered_open_questions]
        normalized_signals = [self._normalize_question_text(item) for item in signals if item]
        signal_keywords: set[str] = set()
        for item in signals:
            signal_keywords.update(self._extract_topic_keywords(item))
        matched: list[str] = []
        for item in snapshot.section_requirements:
            heading = repair_text_encoding(str(item.get("heading", ""))).strip()
            if not heading:
                continue
            content = repair_text_encoding(snapshot.section_contents.get(heading, ""))
            section_keywords = self._extract_topic_keywords(
                heading,
                str(item.get("goal", "")),
                list(item.get("must_cover", [])),
            )
            score = 0
            normalized_heading = self._normalize_question_text(heading)
            normalized_content = self._normalize_question_text(content)
            for signal in normalized_signals:
                if normalized_heading and normalized_heading in signal:
                    score += 3
                if normalized_content and signal and any(token and token in normalized_content for token in signal_keywords):
                    score += 1
            if section_keywords & signal_keywords:
                score += 2
            if score > 0:
                matched.append(heading)
        return matched or list(snapshot.root_sections) or [item.get("heading", "") for item in snapshot.section_requirements if item.get("heading")]

    # ---- Review helpers --------------------------------------------------

    def _append_review(self, state: TaskState, review: ReviewResult) -> None:
        key = "decision_reviews" if review.review_type == ReviewType.TRADEOFF else "quality_reviews"
        state.metadata.setdefault(key, []).append(review.model_dump(mode="json"))
        template = "decision_log.md.j2" if review.review_type == ReviewType.TRADEOFF else "quality_report.md.j2"
        filename = "decision_log.md" if review.review_type == ReviewType.TRADEOFF else "quality_report.md"
        rendered = self.services.templates.render(template, reviews=state.metadata[key])
        self.services.artifacts.write_text(self.services.artifacts.task_dir(state.task_id) / filename, rendered)

    # ---- Status transitions and utilities --------------------------------

    def _approved_next_status(self, current: TaskStatus) -> TaskStatus:
        mapping = {
            TaskStatus.WAITING_CONFIRM_SOLUTION: TaskStatus.DESIGNING_ROADMAP,
            TaskStatus.WAITING_CONFIRM_ROADMAP: TaskStatus.SPLITTING_MODULES,
            TaskStatus.WAITING_CONFIRM_MODULES: TaskStatus.WRITING_MODULE_FUNCTIONS,
            TaskStatus.WAITING_CONFIRM_FUNCTIONS: TaskStatus.GENERATING_PRD,
            TaskStatus.WAITING_CONFIRM_FINAL_PRD: TaskStatus.COMPLETED,
        }
        return mapping[current]

    def _resume_status_from_blocked_state(self, blocked_state: TaskStatus, stage: WorkflowStage | None) -> TaskStatus:
        if blocked_state in EXECUTION_STATUS_TO_STAGE:
            return blocked_state
        if stage is None:
            raise WorkflowError("Blocked task is missing current stage for recovery")
        return STAGE_DEFINITIONS[stage].execution_status

    def _check_consistency(self, state: TaskState) -> str | None:
        if state.current_stage == WorkflowStage.REQUIREMENT_UNDERSTANDING:
            return None
        task_dir = self.services.artifacts.task_dir(state.task_id)
        stage_order = list(STAGE_DEFINITIONS.keys())
        current_index = stage_order.index(state.current_stage)
        prerequisite_definitions = [STAGE_DEFINITIONS[stage] for stage in stage_order[:current_index]]
        has_prerequisite_artifacts = all((task_dir / definition.artifact_filename).exists() for definition in prerequisite_definitions)
        open_count = sum(
            1
            for item in state.metadata.get("open_questions", [])
            if item["status"] == "OPEN" and bool(item.get("blocking", False))
        )
        return self.services.consistency.validate(has_prerequisite_artifacts, open_count)

    def _transition(self, state: TaskState, status: TaskStatus, event: WorkflowEvent, stage: WorkflowStage | None) -> None:
        state.previous_status = state.status
        state.status = status
        state.current_stage = stage
        state.last_event = event
        state.updated_at = utc_now()
        if not self._status_accepts_reply(status):
            state.waiting_for_confirmation = False
            state.confirmation_context = None
        self._write_state(state)
        self.services.prds.sync_session_with_task(state)
        if status == TaskStatus.COMPLETED:
            self.services.prds.maybe_publish_from_task(state)
        self._log(state, "state_transition", {"to": status.value, "event": event.value})

    def _status_accepts_reply(self, status: TaskStatus) -> bool:
        return status in WAITING_STATUS_TO_STAGE or status == TaskStatus.BLOCKED_BY_QUESTION

    def _send_status_update(self, state: TaskState, text: str) -> None:
        try:
            self.services.feishu.send_status_update(state, text)
        except FeishuError as exc:
            self._log(state, "status_update_failed", {"error": str(exc)})

    def _fail(self, state: TaskState, event: WorkflowEvent, message: str) -> None:
        state.last_error = message
        self._transition(state, TaskStatus.FAILED, event, state.current_stage)

    def _write_state(self, state: TaskState) -> None:
        self.services.artifacts.write_json(
            self.services.artifacts.ensure_task_dir(state.task_id) / "state.json",
            state.model_dump(mode="json"),
        )

    def _write_reference_documents(self, task_dir: Path, reference_documents: list[dict[str, Any]]) -> None:
        if not reference_documents:
            self.services.artifacts.write_text(task_dir / "reference_documents.md", "No reference documents provided.\n")
            return
        lines: list[str] = ["# Reference Documents", ""]
        for item in reference_documents:
            lines.extend(
                [
                    f"## {item['name']}",
                    f"- source: {item['path']}",
                    f"- mode: {item['mode']}",
                    f"- estimated_tokens: {item['estimated_tokens']}",
                    "",
                    str(item["content"]),
                    "",
                ]
            )
        self.services.artifacts.write_text(task_dir / "reference_documents.md", "\n".join(lines).rstrip() + "\n")

    def _log(self, state: TaskState, event: str, payload: dict[str, Any]) -> None:
        self.services.artifacts.append_jsonl(
            self.services.artifacts.ensure_task_dir(state.task_id) / "runtime_log.jsonl",
            {"timestamp": utc_now(), "event": event, "task_id": state.task_id, **payload},
        )
