from __future__ import annotations

from pathlib import Path

from writeprd.context import ContextBuilder
from writeprd.llm import LLMGateway
from writeprd.models import OpenQuestion, ReviewLLMOutput, ReviewResult, ReviewType, TaskState
from writeprd.prompting import PromptManager


class ReviewEngine:
    def __init__(self, prompts: PromptManager, llm: LLMGateway, context_builder: ContextBuilder, runs_dir: Path | None = None) -> None:
        self.prompts = prompts
        self.llm = llm
        self.context_builder = context_builder
        self.runs_dir = runs_dir

    def review(self, review_type: ReviewType, state: TaskState, artifact_text: str) -> tuple[ReviewResult, str]:
        stage_name = state.current_stage.value if state.current_stage else "unknown"
        prompt_name = "decision_tradeoff.system.md" if review_type == ReviewType.TRADEOFF else "quality_check.system.md"
        prompt, prompt_hash = self.prompts.render(
            prompt_name,
            context=self.context_builder.build_review_context(state, artifact_text),
        )
        trace_dir = None
        if self.runs_dir is not None:
            trace_dir = self.runs_dir / state.task_id / "llm_traces" / f"{stage_name}_{review_type.value}"
        raw = self.llm.generate_structured(prompt, ReviewLLMOutput, trace_dir=trace_dir)
        prefix = f"Q-review-{review_type.value}-{stage_name}"
        questions = [
            OpenQuestion(
                question_id=f"{prefix}-{index:03d}",
                stage=stage_name,
                question=item["question"],
                impact=item.get("impact", "Not specified"),
                options=item.get("options", []),
                default_assumption=item.get("default_assumption", ""),
                blocking=bool(item.get("blocking", False)),
            )
            for index, item in enumerate(raw.open_questions, start=1)
        ]
        return (
            ReviewResult(
                review_type=review_type,
                stage=stage_name,
                result=raw.result,
                summary=raw.summary,
                issues=raw.issues,
                evidence=raw.evidence,
                recommendations=raw.recommendations,
                open_questions=questions,
            ),
            prompt_hash,
        )


class ConsistencyChecker:
    def validate(self, has_prerequisite_artifacts: bool, open_question_count: int) -> str | None:
        if not has_prerequisite_artifacts:
            return "Missing prerequisite artifacts for the current stage"
        if open_question_count:
            return "Open questions remain unresolved while workflow is progressing"
        return None
