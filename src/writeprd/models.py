from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ConfirmationMode(str, Enum):
    MANUAL_FALLBACK = "MANUAL_FALLBACK"
    PUBLIC_WEBHOOK = "PUBLIC_WEBHOOK"
    LONG_CONNECTION = "LONG_CONNECTION"


class ReviewType(str, Enum):
    TRADEOFF = "tradeoff"
    QUALITY = "quality"


class ReviewOutcome(str, Enum):
    PASS = "PASS"
    PASS_WITH_RISK = "PASS_WITH_RISK"
    FAIL = "FAIL"


class WorkflowStage(str, Enum):
    REQUIREMENT_UNDERSTANDING = "requirement_understanding"
    SOLUTION_DESIGN = "solution_design"
    ROADMAP_DESIGN = "roadmap_design"
    MODULE_SPLIT = "module_split"
    MODULE_FUNCTION = "module_function"
    FINAL_PRD = "final_prd"


class GenerationMode(str, Enum):
    SINGLE_PASS = "single_pass"
    RECURSIVE_SECTION = "recursive_section"


class SectionContentMode(str, Enum):
    COMPLETE = "complete"
    NEED_EXPAND = "need_expand"


class TaskStatus(str, Enum):
    INIT = "INIT"
    UNDERSTANDING_REQUIREMENT = "UNDERSTANDING_REQUIREMENT"
    REQUIREMENT_READY = "REQUIREMENT_READY"
    DESIGNING_SOLUTION = "DESIGNING_SOLUTION"
    SOLUTION_TRADEOFF_DONE = "SOLUTION_TRADEOFF_DONE"
    SOLUTION_QC_DONE = "SOLUTION_QC_DONE"
    WAITING_CONFIRM_SOLUTION = "WAITING_CONFIRM_SOLUTION"
    DESIGNING_ROADMAP = "DESIGNING_ROADMAP"
    ROADMAP_TRADEOFF_DONE = "ROADMAP_TRADEOFF_DONE"
    ROADMAP_QC_DONE = "ROADMAP_QC_DONE"
    WAITING_CONFIRM_ROADMAP = "WAITING_CONFIRM_ROADMAP"
    SPLITTING_MODULES = "SPLITTING_MODULES"
    MODULES_TRADEOFF_DONE = "MODULES_TRADEOFF_DONE"
    MODULES_QC_DONE = "MODULES_QC_DONE"
    WAITING_CONFIRM_MODULES = "WAITING_CONFIRM_MODULES"
    WRITING_MODULE_FUNCTIONS = "WRITING_MODULE_FUNCTIONS"
    FUNCTIONS_TRADEOFF_DONE = "FUNCTIONS_TRADEOFF_DONE"
    FUNCTIONS_QC_DONE = "FUNCTIONS_QC_DONE"
    WAITING_CONFIRM_FUNCTIONS = "WAITING_CONFIRM_FUNCTIONS"
    GENERATING_PRD = "GENERATING_PRD"
    PRD_TRADEOFF_DONE = "PRD_TRADEOFF_DONE"
    PRD_QC_DONE = "PRD_QC_DONE"
    WAITING_CONFIRM_FINAL_PRD = "WAITING_CONFIRM_FINAL_PRD"
    BLOCKED_BY_QUESTION = "BLOCKED_BY_QUESTION"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class PRDStatus(str, Enum):
    ACTIVE = "ACTIVE"
    ARCHIVED = "ARCHIVED"


class PRDSessionType(str, Enum):
    CREATE = "create"
    EDIT = "edit"
    QA = "qa"


class AgentIntent(str, Enum):
    CREATE = "create"
    EDIT = "edit"
    ASK = "ask"


class WorkflowEvent(str, Enum):
    TASK_CREATED = "TASK_CREATED"
    TASK_STARTED = "TASK_STARTED"
    STAGE_EXECUTION_SUCCEEDED = "STAGE_EXECUTION_SUCCEEDED"
    STAGE_EXECUTION_FAILED = "STAGE_EXECUTION_FAILED"
    TRADEOFF_SUCCEEDED = "TRADEOFF_SUCCEEDED"
    TRADEOFF_FAILED = "TRADEOFF_FAILED"
    QUALITY_CHECK_PASSED = "QUALITY_CHECK_PASSED"
    QUALITY_CHECK_PASSED_WITH_RISK = "QUALITY_CHECK_PASSED_WITH_RISK"
    QUALITY_CHECK_FAILED = "QUALITY_CHECK_FAILED"
    OPEN_QUESTION_DETECTED = "OPEN_QUESTION_DETECTED"
    QUESTION_RESOLVED = "QUESTION_RESOLVED"
    CONFIRMATION_SENT = "CONFIRMATION_SENT"
    CONFIRMATION_SEND_FAILED = "CONFIRMATION_SEND_FAILED"
    REPLY_RECEIVED = "REPLY_RECEIVED"
    REPLY_TIMEOUT = "REPLY_TIMEOUT"
    TASK_PAUSED = "TASK_PAUSED"
    TASK_RESUMED = "TASK_RESUMED"
    USER_APPROVED = "USER_APPROVED"
    USER_MODIFIED = "USER_MODIFIED"
    USER_SUPPLEMENTED = "USER_SUPPLEMENTED"
    USER_REDO_REQUESTED = "USER_REDO_REQUESTED"
    USER_UNKNOWN_REPLY = "USER_UNKNOWN_REPLY"
    CONSISTENCY_ERROR = "CONSISTENCY_ERROR"
    FATAL_ERROR = "FATAL_ERROR"


class OpenQuestion(BaseModel):
    question_id: str
    stage: str
    question: str
    impact: str
    options: list[str] = Field(default_factory=list)
    default_assumption: str = ""
    blocking: bool = False
    status: str = "OPEN"
    answered_at: datetime | None = None
    updated_at: datetime = Field(default_factory=utc_now)


class ConfirmationContext(BaseModel):
    stage: str
    message_id: str
    mode: ConfirmationMode
    sent_at: datetime


class FeedbackEntry(BaseModel):
    text: str
    created_at: datetime = Field(default_factory=utc_now)
    source: str = "manual"


class ReviewResult(BaseModel):
    review_type: ReviewType
    stage: str
    result: ReviewOutcome
    summary: str
    issues: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    open_questions: list[OpenQuestion] = Field(default_factory=list)
    requires_user_confirmation: bool = True


class ResearchQuery(BaseModel):
    stage: str
    source: str
    query: str
    question: str = ""


class ResearchCitation(BaseModel):
    title: str
    url: str
    snippet: str = ""
    source_tier: str = "TIER_2"


class ResearchFinding(BaseModel):
    stage: str
    source: str
    query: str
    question: str = ""
    recommendation: str = ""
    alternatives: list[str] = Field(default_factory=list)
    reasoning_summary: str = ""
    citations: list[ResearchCitation] = Field(default_factory=list)
    source_tier: str = "TIER_2"
    created_at: datetime = Field(default_factory=utc_now)


class StageResult(BaseModel):
    stage: str
    title: str
    artifact_path: str
    summary: str
    content: str
    confirmed_facts: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    open_questions: list[OpenQuestion] = Field(default_factory=list)
    next_suggested_stage: str | None = None


class StageSummary(BaseModel):
    stage: str
    status: str
    summary: str
    assumptions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    timestamp: datetime = Field(default_factory=utc_now)


class StageSnapshot(BaseModel):
    stage: str
    artifact_path: str
    title: str
    summary: str
    assumptions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    root_sections: list[str] = Field(default_factory=list)
    section_requirements: list[dict[str, Any]] = Field(default_factory=list)
    section_contents: dict[str, str] = Field(default_factory=dict)
    revision_number: int = 1
    updated_at: datetime = Field(default_factory=utc_now)


class StageRevisionRequest(BaseModel):
    stage: str
    event: str
    feedback_text: str = ""
    answered_open_questions: list[str] = Field(default_factory=list)
    affected_sections: list[str] = Field(default_factory=list)
    requires_full_regeneration: bool = False
    created_at: datetime = Field(default_factory=utc_now)


class TaskMetadata(BaseModel):
    """Typed metadata container for TaskState.

    Uses ``extra="allow"`` so legacy or ad-hoc keys still round-trip through
    serialization.  Dict-style access (``[]``, ``.get``, ``.setdefault``) is
    supported for backward compatibility with code that treats metadata as a
    plain dict.
    """

    model_config = {"extra": "allow"}

    initial_requirement: str = ""
    feedback_history: list[dict[str, Any]] = Field(default_factory=list)
    open_questions: list[dict[str, Any]] = Field(default_factory=list)
    research_findings: list[dict[str, Any]] = Field(default_factory=list)
    research_attempts: dict[str, int] = Field(default_factory=dict)
    research_skipped_reasons: list[dict[str, Any]] = Field(default_factory=list)
    decision_reviews: list[dict[str, Any]] = Field(default_factory=list)
    quality_reviews: list[dict[str, Any]] = Field(default_factory=list)
    stage_summaries: list[dict[str, Any]] = Field(default_factory=list)
    stage_validation_warnings: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    stage_snapshots: dict[str, dict[str, Any]] = Field(default_factory=dict)
    pending_stage_revision: dict[str, Any] | None = None
    stage_revision_history: list[dict[str, Any]] = Field(default_factory=list)
    reference_documents: list[dict[str, Any]] = Field(default_factory=list)
    question_resolution_cycles: dict[str, int] = Field(default_factory=dict)
    stage_section_requirements: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    prd_context: dict[str, Any] | None = None

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return getattr(self, key)
        except AttributeError:
            return default

    def setdefault(self, key: str, default: Any = None) -> Any:
        try:
            value = getattr(self, key)
        except AttributeError:
            value = None
        if value is None:
            setattr(self, key, default)
            return default
        return value

    def __getitem__(self, key: str) -> Any:
        try:
            return getattr(self, key)
        except AttributeError:
            raise KeyError(key) from None

    def __setitem__(self, key: str, value: Any) -> None:
        setattr(self, key, value)

    def __contains__(self, key: str) -> bool:
        return hasattr(self, key)

    def update(self, other: dict[str, Any]) -> None:
        for key, value in other.items():
            setattr(self, key, value)


class TaskState(BaseModel):
    task_id: str
    title: str
    status: TaskStatus = TaskStatus.INIT
    previous_status: TaskStatus | None = None
    current_stage: WorkflowStage | None = None
    last_event: WorkflowEvent = WorkflowEvent.TASK_CREATED
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    waiting_for_confirmation: bool = False
    confirmation_context: ConfirmationContext | None = None
    blocked_from_state: TaskStatus | None = None
    paused_from_state: TaskStatus | None = None
    last_error: str | None = None
    prompt_versions: dict[str, str] = Field(default_factory=dict)
    metadata: TaskMetadata = Field(default_factory=TaskMetadata)


class PRDDocumentIndexEntry(BaseModel):
    prd_id: str
    title: str
    status: PRDStatus = PRDStatus.ACTIVE
    current_revision: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    source_task_id: str = ""


class PRDIndex(BaseModel):
    version: int = 1
    documents: list[PRDDocumentIndexEntry] = Field(default_factory=list)


class PRDDocument(BaseModel):
    prd_id: str
    title: str
    status: PRDStatus = PRDStatus.ACTIVE
    current_revision: str | None = None
    latest_session_id: str = ""
    source_task_id: str = ""
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    revision_chain: list[str] = Field(default_factory=list)


class RevisionSummary(BaseModel):
    prd_id: str
    revision: str
    base_revision: str | None = None
    title: str
    summary: str
    change_type: str
    change_intent: str
    affected_sections: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)
    created_from_session_id: str = ""


class DecisionLogEntry(BaseModel):
    kind: str
    section: str
    decision: str
    reason: str
    evidence: list[str] = Field(default_factory=list)


class DecisionLog(BaseModel):
    prd_id: str
    revision: str
    entries: list[DecisionLogEntry] = Field(default_factory=list)


class AffectedSection(BaseModel):
    heading: str
    path: list[str] = Field(default_factory=list)
    action: str = "modified"


class AffectedSectionsLog(BaseModel):
    prd_id: str
    revision: str
    sections: list[AffectedSection] = Field(default_factory=list)


class RevisionSource(BaseModel):
    prd_id: str
    revision: str
    source_task_id: str
    source_session_id: str
    session_type: PRDSessionType
    base_revision: str | None = None
    published_at: datetime = Field(default_factory=utc_now)


class PRDSession(BaseModel):
    session_id: str
    prd_id: str
    session_type: PRDSessionType
    status: str
    task_id: str = ""
    base_revision: str | None = None
    target_revision: str | None = None
    user_request: str = ""
    detected_targets: list[str] = Field(default_factory=list)
    result_summary: str = ""
    question: str = ""
    answer_summary: str = ""
    cited_sections: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class AgentPlan(BaseModel):
    intent: AgentIntent
    summary: str = ""
    steps: list[str] = Field(default_factory=list)
    target_prd_id: str = ""
    target_revision: str = ""


class ImpactAnalysisOutput(BaseModel):
    change_intent: str
    affected_sections: list[str] = Field(default_factory=list)
    requires_structure_change: bool = False
    edit_plan: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)


class DraftResult(BaseModel):
    task_id: str = ""
    status: str = ""
    artifact_path: str = ""
    content: str = ""
    assumptions: list[str] = Field(default_factory=list)
    pending_confirmations: list[OpenQuestion] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)


class AppConfig(BaseModel):
    project_root: str = "."
    runs_dir: str = "runs"
    prds_dir: str = "prds"
    memory_dir: str = "memory"
    prompts_dir: str = "prompts"
    templates_dir: str = "templates"
    confirmation_mode: ConfirmationMode = ConfirmationMode.MANUAL_FALLBACK
    log_level: str = "INFO"
    reply_timeout_minutes: int = 120
    max_auto_iterations: int = 24
    webhook_host: str = "127.0.0.1"
    webhook_port: int = 8080
    webhook_path: str = "/feishu/webhook"
    reply_auto_resume: bool | None = None
    webhook_auto_resume: bool = True
    reference_inline_threshold_tokens: int = 3000
    reference_summary_max_chars: int = 4000
    research_enabled: bool = False
    research_trigger_mode: str = "blocked_question_only"
    research_max_queries_per_stage: int = 2
    research_max_sources_per_query: int = 4
    research_require_citations: bool = True
    research_source_policy: str = "tiered_whitelist"


class ModelConfig(BaseModel):
    base_url: str
    api_key_env: str
    model: str
    temperature: float = 0.2
    timeout_s: int = 60
    max_tokens: int = 4000
    max_retries: int = 2


class FeishuConfig(BaseModel):
    app_id: str
    app_secret_env: str
    receive_id_type: str
    receive_id: str
    message_template_name: str = "default_confirmation"
    webhook_verification_token_env: str = "FEISHU_VERIFICATION_TOKEN"
    webhook_encrypt_key_env: str = "FEISHU_ENCRYPT_KEY"


class StageLLMOutput(BaseModel):
    title: str
    summary: str
    content: str
    assumptions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    open_questions: list[dict[str, Any]] = Field(default_factory=list)


class RootSectionSpec(BaseModel):
    heading: str
    goal: str = ""
    must_cover: list[str] = Field(default_factory=list)


class FrameworkSectionNode(BaseModel):
    heading: str
    goal: str = ""
    must_cover: list[str] = Field(default_factory=list)
    estimated_tokens: int = 0
    needs_expand: bool = False


class SectionNode(BaseModel):
    heading: str
    goal: str = ""
    must_cover: list[str] = Field(default_factory=list)
    estimated_tokens: int = 0
    needs_expand: bool = False
    children: list["SectionNode"] = Field(default_factory=list)


class TemplateDecision(BaseModel):
    action: str
    section_heading: str
    reason: str = ""
    based_on_template_heading: str = ""


class StageOverviewOutput(BaseModel):
    title: str
    summary: str
    assumptions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    open_questions: list[dict[str, Any]] = Field(default_factory=list)


class RootFrameworkOutput(BaseModel):
    sections: list[FrameworkSectionNode] = Field(default_factory=list)
    template_decisions: list[TemplateDecision] = Field(default_factory=list)


class SectionFrameworkOutput(BaseModel):
    children: list[FrameworkSectionNode] = Field(default_factory=list)


class SectionContentOutput(BaseModel):
    mode: SectionContentMode = SectionContentMode.COMPLETE
    content: str = ""


SectionNode.model_rebuild()


class PRDQAOutput(BaseModel):
    answer: str
    cited_sections: list[str] = Field(default_factory=list)
    confidence: str = ""
    follow_up_questions: list[str] = Field(default_factory=list)


class ReviewLLMOutput(BaseModel):
    result: ReviewOutcome
    summary: str
    issues: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    open_questions: list[dict[str, Any]] = Field(default_factory=list)


class ResearchFindingLLMOutput(BaseModel):
    recommendation: str = ""
    alternatives: list[str] = Field(default_factory=list)
    reasoning_summary: str = ""
    citations: list[ResearchCitation] = Field(default_factory=list)
