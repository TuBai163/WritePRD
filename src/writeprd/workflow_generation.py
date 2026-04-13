from __future__ import annotations

import json
import time
from pathlib import Path
import re
from typing import Any, TYPE_CHECKING

from writeprd.llm import LLMTruncatedError
from writeprd.models import (
    FrameworkSectionNode,
    GenerationMode,
    OpenQuestion,
    RootFrameworkOutput,
    SectionContentMode,
    SectionContentOutput,
    SectionFrameworkOutput,
    SectionNode,
    StageLLMOutput,
    StageOverviewOutput,
    StageRevisionRequest,
    StageSnapshot,
    TaskState,
    WorkflowStage,
)
from writeprd.stage_catalog import STAGE_DEFINITIONS, StageDefinition
from writeprd.utils import estimate_tokens, repair_text_encoding

if TYPE_CHECKING:
    from writeprd.workflow import ApplicationServices

_ROOT_FRAMEWORK_DIAG_LOG = Path(__file__).resolve().parents[2] / "writeprd-root-framework-diagnostics.log"


def _write_root_framework_diag(payload: dict[str, Any]) -> None:
    # #region agent log
    try:
        line = {
            "timestamp": time.time(),
            "location": "workflow_generation._generate_root_framework",
            **payload,
        }
        with open(_ROOT_FRAMEWORK_DIAG_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass
    # #endregion


class WorkflowGenerationMixin:
    MAX_SECTION_DEPTH = 4
    MAX_SECTION_CHILDREN = 8
    MAX_SECTION_RETRIES = 2
    INVALID_CONTENT_MARKERS = {"待补充", "此处略", "todo", "tbd", "coming soon"}

    OVERVIEW_REVISION_PROMPT = "recursive.overview_revision.system.md"
    CONTENT_REVISION_PROMPT = "recursive.content_revision.system.md"

    services: ApplicationServices

    def _generate_single_pass_stage(
        self,
        state: TaskState,
        definition: StageDefinition,
        task_dir: Path,
    ) -> tuple[StageLLMOutput, str]:
        from writeprd.workflow import WorkflowError

        if not definition.prompt_name:
            raise WorkflowError(f"Stage {definition.stage.value} is missing prompt_name")
        prompt, prompt_hash = self.services.prompts.render(
            definition.prompt_name,
            context=self.services.context_builder.build_stage_context(state),
        )
        trace_dir = task_dir / "llm_traces" / definition.stage.value
        raw = self.services.llm.generate_structured(prompt, StageLLMOutput, trace_dir=trace_dir)
        return raw, prompt_hash

    def _generate_recursive_stage(
        self,
        state: TaskState,
        definition: StageDefinition,
        task_dir: Path,
    ) -> tuple[StageLLMOutput, dict[str, str], list[OpenQuestion]]:
        from writeprd.workflow import WorkflowError

        if (
            not definition.overview_prompt_name
            or not definition.framework_root_prompt_name
            or not definition.framework_child_prompt_name
            or not definition.content_prompt_name
        ):
            raise WorkflowError(f"Stage {definition.stage.value} is missing recursive prompt configuration")

        prompt_versions: dict[str, str] = {}
        revision_request = self._load_pending_stage_revision(state, definition.stage)
        snapshot = self._load_stage_snapshot(state, definition.stage)

        if revision_request and snapshot and not revision_request.requires_full_regeneration:
            overview = self._revise_stage_overview(state, definition, snapshot, revision_request, task_dir, prompt_versions)
        else:
            overview = self._generate_stage_overview(state, definition, task_dir, prompt_versions)
        root_questions = self._normalize_questions(definition.stage, overview.open_questions, state)
        root_questions, research_root_questions = self._triage_questions(
            definition.stage,
            root_questions,
            state,
            source="overview",
        )
        blocking_root_questions, pending_root_questions = self._partition_questions(root_questions)
        if blocking_root_questions:
            raw = StageLLMOutput(
                title=overview.title,
                summary=overview.summary,
                content="",
                assumptions=overview.assumptions,
                risks=overview.risks,
                open_questions=[item.model_dump(mode="json") for item in pending_root_questions],
            )
            return raw, prompt_versions, blocking_root_questions

        if research_root_questions:
            if self._maybe_research_questions(state, definition.stage, "overview", research_root_questions, task_dir):
                return self._generate_recursive_stage(state, definition, task_dir)

        rendered_sections: list[str] = []
        if revision_request and snapshot and not revision_request.requires_full_regeneration:
            sections = self._deterministic_root_sections(definition, snapshot=snapshot)
        else:
            framework = self._generate_root_framework(state, definition, overview.summary, task_dir, prompt_versions)
            sections = self._framework_sections_to_section_nodes(framework.sections)
        existing_sections = snapshot.section_contents if snapshot and revision_request and not revision_request.requires_full_regeneration else {}
        affected_sections = set(revision_request.affected_sections) if revision_request else set()
        for index, section in enumerate(sections, start=1):
            if (
                revision_request
                and snapshot
                and not revision_request.requires_full_regeneration
                and section.heading not in affected_sections
                and existing_sections.get(section.heading)
            ):
                rendered_sections.append(existing_sections[section.heading])
                continue
            rendered_sections.append(
                self._expand_section_node(
                    state=state,
                    definition=definition,
                    overview_summary=overview.summary,
                    node=section,
                    depth=1,
                    path_indices=[index],
                    parent_chain=[],
                    task_dir=task_dir,
                    prompt_versions=prompt_versions,
                    revision_snapshot=snapshot if revision_request else None,
                    revision_request=revision_request if revision_request and section.heading in affected_sections else None,
                    expanded_paths=set(),
                )
            )
        state.metadata.setdefault("stage_section_requirements", {})[definition.stage.value] = [
            self._serialize_section_requirement(section) for section in sections
        ]
        content = "\n\n".join(part for part in rendered_sections if part).strip()
        raw = StageLLMOutput(
            title=overview.title,
            summary=overview.summary,
            content=content,
            assumptions=overview.assumptions,
            risks=overview.risks,
            open_questions=[item.model_dump(mode="json") for item in pending_root_questions],
        )
        return raw, prompt_versions, []

    def _generate_stage_overview(
        self,
        state: TaskState,
        definition: StageDefinition,
        task_dir: Path,
        prompt_versions: dict[str, str],
    ) -> StageOverviewOutput:
        overview_context = self.services.context_builder.build_overview_context(state, definition.stage)
        prompt, prompt_hash = self.services.prompts.render(
            definition.overview_prompt_name,
            context=overview_context,
        )
        prompt_versions[definition.overview_prompt_name] = prompt_hash
        trace_dir = task_dir / "llm_traces" / f"{definition.stage.value}_overview"
        return self.services.llm.generate_structured(
            prompt,
            StageOverviewOutput,
            trace_dir=trace_dir,
            max_tokens=self._overview_max_tokens(definition.stage),
        )

    def _revise_stage_overview(
        self,
        state: TaskState,
        definition: StageDefinition,
        snapshot: StageSnapshot,
        revision_request: StageRevisionRequest,
        task_dir: Path,
        prompt_versions: dict[str, str],
    ) -> StageOverviewOutput:
        prompt, prompt_hash = self.services.prompts.render(
            self.OVERVIEW_REVISION_PROMPT,
            context=self.services.context_builder.build_overview_revision_context(
                state,
                definition.stage,
                snapshot,
                revision_request,
            ),
        )
        prompt_versions[self.OVERVIEW_REVISION_PROMPT] = prompt_hash
        trace_dir = task_dir / "llm_traces" / f"{definition.stage.value}_overview_revision"
        return self.services.llm.generate_structured(
            prompt,
            StageOverviewOutput,
            trace_dir=trace_dir,
            max_tokens=self._overview_max_tokens(definition.stage),
        )

    def _deterministic_root_sections(
        self,
        definition: StageDefinition,
        snapshot: StageSnapshot | None = None,
    ) -> list[SectionNode]:
        if snapshot and snapshot.section_requirements:
            return [self._deserialize_section_requirement(item) for item in snapshot.section_requirements]
        return [
            SectionNode(
                heading=item.heading,
                goal=item.goal,
                must_cover=list(item.must_cover),
                estimated_tokens=max(1200, 400 * max(1, len(item.must_cover))),
                needs_expand=False,
            )
            for item in definition.suggested_root_sections
        ]

    def _generate_root_framework(
        self,
        state: TaskState,
        definition: StageDefinition,
        overview_summary: str,
        task_dir: Path,
        prompt_versions: dict[str, str],
    ) -> RootFrameworkOutput:
        from writeprd.workflow import RetryableWorkflowError, WorkflowError

        last_error: str | None = None
        for attempt in range(self.MAX_SECTION_RETRIES + 1):
            # #region agent log
            _hint = last_error
            _write_root_framework_diag(
                {
                    "message": "root_framework_attempt_start",
                    "task_id": state.task_id,
                    "stage": definition.stage.value,
                    "attempt": attempt,
                    "max_attempts": self.MAX_SECTION_RETRIES + 1,
                    "has_correction_hint": bool(_hint),
                    "correction_hint_preview": (
                        (_hint[:200] + "...") if _hint and len(_hint) > 200 else _hint
                    ),
                }
            )
            # #endregion
            context = self.services.context_builder.build_framework_context(
                state=state,
                stage=definition.stage,
                overview_summary=overview_summary,
                parent_chain=[],
                suggested_root_sections=definition.suggested_root_sections,
                correction_hint=last_error,
            )
            prompt, prompt_hash = self.services.prompts.render(
                definition.framework_root_prompt_name,
                context=context,
                current_node_json="null",
                suggested_template_json=json.dumps(
                    [item.model_dump(mode="json") for item in definition.suggested_root_sections],
                    ensure_ascii=False,
                    indent=2,
                ),
                required_sections_json=json.dumps(definition.required_root_sections, ensure_ascii=False, indent=2),
                depth="1",
                max_depth=str(self.MAX_SECTION_DEPTH),
                safe_output_budget=str(self._safe_output_budget(self._framework_max_tokens(definition.stage))),
            )
            prompt_versions[definition.framework_root_prompt_name] = prompt_hash
            trace_name = (
                f"{definition.stage.value}_root_framework"
                if attempt == 0
                else f"{definition.stage.value}_root_framework_attempt_{attempt}"
            )
            trace_dir = task_dir / "llm_traces" / trace_name
            framework = self.services.llm.generate_structured(
                prompt,
                RootFrameworkOutput,
                trace_dir=trace_dir,
                max_tokens=self._framework_max_tokens(definition.stage),
            )
            try:
                self._validate_root_framework(
                    definition,
                    overview_summary,
                    framework,
                    trace_dir,
                    state=state,
                )
                # #region agent log
                _write_root_framework_diag(
                    {
                        "message": "root_framework_validation_ok",
                        "task_id": state.task_id,
                        "stage": definition.stage.value,
                        "attempt": attempt,
                        "trace_dir": str(trace_dir),
                    }
                )
                # #endregion
                return framework
            except RetryableWorkflowError as exc:
                # #region agent log
                _write_root_framework_diag(
                    {
                        "message": "root_framework_retryable_error",
                        "task_id": state.task_id,
                        "stage": definition.stage.value,
                        "attempt": attempt,
                        "exc_type": type(exc).__name__,
                        "exc_module": type(exc).__module__,
                        "isinstance_retryable": isinstance(exc, RetryableWorkflowError),
                        "retryable_class_module": getattr(RetryableWorkflowError, "__module__", ""),
                        "will_retry": attempt < self.MAX_SECTION_RETRIES,
                        "error": str(exc),
                    }
                )
                # #endregion
                if attempt >= self.MAX_SECTION_RETRIES:
                    raise WorkflowError(str(exc)) from exc
                last_error = str(exc)
                self._log(
                    state,
                    "root_framework_retry",
                    {"attempt": attempt + 1, "reason": last_error},
                )
            except WorkflowError as exc:
                # #region agent log
                _write_root_framework_diag(
                    {
                        "message": "root_framework_non_retryable_workflow_error",
                        "task_id": state.task_id,
                        "stage": definition.stage.value,
                        "attempt": attempt,
                        "exc_type": type(exc).__name__,
                        "exc_module": type(exc).__module__,
                        "isinstance_retryable": isinstance(exc, RetryableWorkflowError),
                        "error": str(exc),
                    }
                )
                # #endregion
                raise
            except Exception as exc:
                # #region agent log
                _write_root_framework_diag(
                    {
                        "message": "root_framework_unexpected_exception",
                        "task_id": state.task_id,
                        "stage": definition.stage.value,
                        "attempt": attempt,
                        "exc_type": type(exc).__name__,
                        "exc_module": type(exc).__module__,
                        "error": str(exc),
                    }
                )
                # #endregion
                raise
        # #region agent log
        _write_root_framework_diag(
            {
                "message": "root_framework_loop_exhausted_without_return",
                "task_id": state.task_id,
                "stage": definition.stage.value,
            }
        )
        # #endregion
        raise WorkflowError("root framework generation exhausted retries")

    def _expand_section_node(
        self,
        state: TaskState,
        definition: StageDefinition,
        overview_summary: str,
        node: SectionNode,
        depth: int,
        path_indices: list[int],
        parent_chain: list[SectionNode],
        task_dir: Path,
        prompt_versions: dict[str, str],
        revision_snapshot: StageSnapshot | None = None,
        revision_request: StageRevisionRequest | None = None,
        expanded_paths: set[tuple[int, ...]] | None = None,
    ) -> str:
        from writeprd.workflow import RetryableWorkflowError, WorkflowError

        if depth > self.MAX_SECTION_DEPTH:
            return self._compose_section(node.heading, self._generate_leaf_fallback_content(node), depth)
        try:
            self._validate_section_nodes([node], definition.stage, depth=depth, parent_heading=None)
        except RetryableWorkflowError as exc:
            if "recursion limit" in str(exc).lower():
                return self._compose_section(node.heading, self._generate_leaf_fallback_content(node), depth)
            raise
        expanded_paths = expanded_paths or set()
        trace_path = tuple(path_indices)

        for attempt in range(self.MAX_SECTION_RETRIES + 1):
            must_expand = self._should_expand_node(node, definition.stage, depth) and depth < (self.MAX_SECTION_DEPTH - 1)
            trace_kind = "content_revision" if revision_request else "content"
            trace_dir = task_dir / "llm_traces" / self._trace_name(definition.stage, trace_kind, path_indices, node.heading, attempt)
            prompt_name = definition.content_prompt_name
            if revision_request and revision_snapshot:
                prompt_name = self.CONTENT_REVISION_PROMPT
                prompt, prompt_hash = self.services.prompts.render(
                    prompt_name,
                    context=self.services.context_builder.build_content_revision_context(
                        state,
                        definition.stage,
                        overview_summary,
                        node,
                        parent_chain,
                        revision_snapshot,
                        revision_request,
                    ),
                    section_json=json.dumps(node.model_dump(mode="json"), ensure_ascii=False, indent=2),
                    section_heading=node.heading,
                    section_goal=node.goal,
                    depth=str(depth),
                    max_depth=str(self.MAX_SECTION_DEPTH),
                    safe_output_budget=str(self._safe_output_budget(self._content_max_tokens(definition.stage))),
                    must_expand="true" if must_expand else "false",
                )
            else:
                prompt, prompt_hash = self.services.prompts.render(
                    prompt_name,
                    context=self.services.context_builder.build_content_context(
                        state=state,
                        stage=definition.stage,
                        overview_summary=overview_summary,
                        node=node,
                        parent_chain=parent_chain,
                    ),
                    section_json=json.dumps(node.model_dump(mode="json"), ensure_ascii=False, indent=2),
                    section_heading=node.heading,
                    section_goal=node.goal,
                    depth=str(depth),
                    max_depth=str(self.MAX_SECTION_DEPTH),
                    safe_output_budget=str(self._safe_output_budget(self._content_max_tokens(definition.stage))),
                    must_expand="true" if must_expand else "false",
                )
            prompt_versions[prompt_name] = prompt_hash
            try:
                response = self.services.llm.generate_structured(
                    prompt,
                    SectionContentOutput,
                    trace_dir=trace_dir,
                    max_tokens=self._content_max_tokens(definition.stage),
                )
            except LLMTruncatedError:
                if depth >= self.MAX_SECTION_DEPTH - 1 or trace_path in expanded_paths:
                    return self._compose_section(node.heading, self._generate_leaf_fallback_content(node), depth)
                return self._expand_via_framework(
                    state=state,
                    definition=definition,
                    overview_summary=overview_summary,
                    node=node,
                    depth=depth,
                    path_indices=path_indices,
                    parent_chain=parent_chain,
                    task_dir=task_dir,
                    prompt_versions=prompt_versions,
                    expanded_paths=expanded_paths | {trace_path},
                )

            if response.mode == SectionContentMode.NEED_EXPAND:
                if response.content.strip():
                    raise WorkflowError("invalid recursive structure")
                if depth >= self.MAX_SECTION_DEPTH - 1 or trace_path in expanded_paths:
                    return self._compose_section(node.heading, self._generate_leaf_fallback_content(node), depth)
                return self._expand_via_framework(
                    state=state,
                    definition=definition,
                    overview_summary=overview_summary,
                    node=node,
                    depth=depth,
                    path_indices=path_indices,
                    parent_chain=parent_chain,
                    task_dir=task_dir,
                    prompt_versions=prompt_versions,
                    expanded_paths=expanded_paths | {trace_path},
                )

            content = response.content.strip()
            if self._content_needs_expand(content, definition.stage) and depth < self.MAX_SECTION_DEPTH - 1 and trace_path not in expanded_paths:
                return self._expand_via_framework(
                    state=state,
                    definition=definition,
                    overview_summary=overview_summary,
                    node=node,
                    depth=depth,
                    path_indices=path_indices,
                    parent_chain=parent_chain,
                    task_dir=task_dir,
                    prompt_versions=prompt_versions,
                    expanded_paths=expanded_paths | {trace_path},
                )
            if self._content_needs_expand(content, definition.stage) and depth >= self.MAX_SECTION_DEPTH - 1:
                content = self._generate_leaf_fallback_content(node)
            self._validate_leaf_topic_coverage(
                node,
                content,
                trace_dir,
                state=state,
                stage=definition.stage,
                parent_heading=parent_chain[-1].heading if parent_chain else None,
            )
            return self._compose_section(node.heading, content, depth)

        raise WorkflowError("invalid recursive structure")

    def _expand_via_framework(
        self,
        state: TaskState,
        definition: StageDefinition,
        overview_summary: str,
        node: SectionNode,
        depth: int,
        path_indices: list[int],
        parent_chain: list[SectionNode],
        task_dir: Path,
        prompt_versions: dict[str, str],
        expanded_paths: set[tuple[int, ...]],
    ) -> str:
        from writeprd.workflow import WorkflowError

        try:
            children = self._request_node_framework(
                state=state,
                definition=definition,
                overview_summary=overview_summary,
                node=node,
                depth=depth,
                path_indices=path_indices,
                parent_chain=parent_chain,
                task_dir=task_dir,
                prompt_versions=prompt_versions,
            )
        except WorkflowError:
            return self._compose_section(node.heading, self._generate_leaf_fallback_content(node), depth)
        lines = [f"{'#' * min(depth + 1, 6)} {node.heading}"]
        for index, child in enumerate(children, start=1):
            lines.append(
                self._expand_section_node(
                    state=state,
                    definition=definition,
                    overview_summary=overview_summary,
                    node=child,
                    depth=depth + 1,
                    path_indices=[*path_indices, index],
                    parent_chain=[*parent_chain, node],
                    task_dir=task_dir,
                    prompt_versions=prompt_versions,
                    expanded_paths=expanded_paths,
                )
            )
        return "\n\n".join(part for part in lines if part).strip()

    def _request_node_framework(
        self,
        state: TaskState,
        definition: StageDefinition,
        overview_summary: str,
        node: SectionNode,
        depth: int,
        path_indices: list[int],
        parent_chain: list[SectionNode],
        task_dir: Path,
        prompt_versions: dict[str, str],
    ) -> list[SectionNode]:
        from writeprd.workflow import RetryableWorkflowError, WorkflowError

        request_node = self._prepare_framework_request_node(node)
        last_error: str | None = None
        for attempt in range(self.MAX_SECTION_RETRIES + 1):
            context = self.services.context_builder.build_framework_context(
                state=state,
                stage=definition.stage,
                overview_summary=overview_summary,
                node=request_node,
                parent_chain=parent_chain,
                correction_hint=last_error,
            )
            prompt, prompt_hash = self.services.prompts.render(
                definition.framework_child_prompt_name,
                context=context,
                current_node_json=json.dumps(request_node.model_dump(mode="json"), ensure_ascii=False, indent=2),
                suggested_template_json="[]",
                required_sections_json="[]",
                depth=str(depth),
                max_depth=str(self.MAX_SECTION_DEPTH),
                safe_output_budget=str(self._safe_output_budget(self._framework_max_tokens(definition.stage))),
                max_children=str(self.MAX_SECTION_CHILDREN),
            )
            prompt_versions[definition.framework_child_prompt_name] = prompt_hash
            trace_dir = task_dir / "llm_traces" / self._trace_name(
                definition.stage,
                "framework",
                path_indices,
                node.heading,
                attempt,
            )
            response = self.services.llm.generate_structured(
                prompt,
                SectionFrameworkOutput,
                trace_dir=trace_dir,
                max_tokens=self._framework_max_tokens(definition.stage),
            )
            children = self._framework_sections_to_section_nodes(response.children)
            if len(children) > self.MAX_SECTION_CHILDREN:
                children = self._compact_framework_children(request_node, children)
            try:
                self._validate_framework_children(
                    request_node,
                    children,
                    definition.stage,
                    depth,
                    trace_dir,
                    state=state,
                )
                node.children = children
                return children
            except RetryableWorkflowError as exc:
                if attempt >= self.MAX_SECTION_RETRIES:
                    raise WorkflowError(str(exc)) from exc
                last_error = str(exc)
                self._log(
                    state,
                    "section_framework_retry",
                    {
                        "attempt": attempt + 1,
                        "heading": node.heading,
                        "reason": last_error,
                    },
                )
        raise WorkflowError(f"framework generation exhausted retries for node '{node.heading}'")

    def _prepare_framework_request_node(self, node: SectionNode) -> SectionNode:
        if len(node.must_cover) <= self.MAX_SECTION_CHILDREN:
            return node
        compacted = node.model_copy(deep=True)
        compacted.must_cover = self._compact_requirement_items(node.must_cover, self.MAX_SECTION_CHILDREN)
        compacted.estimated_tokens = min(
            node.estimated_tokens,
            max(node.estimated_tokens // 2, self.MAX_SECTION_CHILDREN * 400),
        )
        return compacted

    def _compact_requirement_items(self, items: list[str], max_children: int) -> list[str]:
        normalized = [repair_text_encoding(str(item)).strip() for item in items if str(item).strip()]
        if len(normalized) <= max_children:
            return normalized
        head_count = max(1, max_children - 1)
        head = normalized[:head_count]
        tail = normalized[head_count:]
        preview = ", ".join(tail[:3])
        if len(tail) > 3:
            preview += ", ..."
        head.append(f"Remaining topics: {preview}")
        return head

    def _compact_framework_children(self, parent: SectionNode, children: list[SectionNode]) -> list[SectionNode]:
        if len(children) <= self.MAX_SECTION_CHILDREN:
            return children
        kept = [child.model_copy(deep=True) for child in children[: self.MAX_SECTION_CHILDREN - 1]]
        overflow = children[self.MAX_SECTION_CHILDREN - 1 :]
        merged_topics: list[str] = []
        for child in overflow:
            if child.heading:
                merged_topics.append(child.heading)
            merged_topics.extend(child.must_cover[:2])
        merged = SectionNode(
            heading="Remaining Supporting Modules",
            goal=f"Cover the remaining subtopics that still belong to {parent.heading}.",
            must_cover=self._compact_requirement_items(merged_topics or [parent.heading], self.MAX_SECTION_CHILDREN),
            estimated_tokens=sum(max(child.estimated_tokens, 180) for child in overflow),
            needs_expand=False,
        )
        return [*kept, merged]

    def _safe_output_budget(self, max_tokens: int) -> int:
        reserve = int(max_tokens * 0.25) + 384
        return max(256, max_tokens - reserve)

    def _overview_max_tokens(self, stage: WorkflowStage) -> int:
        base = self.services.config.model.max_tokens
        return min(base, 2048 if stage != WorkflowStage.FINAL_PRD else 2560)

    def _framework_max_tokens(self, stage: WorkflowStage) -> int:
        base = self.services.config.model.max_tokens
        target = 4096 if stage == WorkflowStage.FINAL_PRD else 3072
        return min(base, target)

    def _content_max_tokens(self, stage: WorkflowStage) -> int:
        base = self.services.config.model.max_tokens
        target = 6144 if stage == WorkflowStage.FINAL_PRD else 5632
        return min(base, target)

    def _should_expand_node(self, node: SectionNode, stage: WorkflowStage, depth: int) -> bool:
        if depth >= self.MAX_SECTION_DEPTH:
            return False
        safe_budget = min(
            self._safe_output_budget(self._content_max_tokens(stage)),
            4800 if stage == WorkflowStage.FINAL_PRD else 4000,
        )
        if node.needs_expand:
            return True
        if node.estimated_tokens > safe_budget:
            return True
        if len(node.must_cover) > 6:
            return True
        heading = node.heading
        if sum(1 for token in ("、", "/", "+", "与", "和", "及") if token in heading) >= 2:
            return True
        if depth >= self.MAX_SECTION_DEPTH - 1 and node.estimated_tokens > safe_budget * 0.6:
            return True
        return False

    def _content_needs_expand(self, content: str, stage: WorkflowStage) -> bool:
        stripped = content.strip()
        if not stripped:
            return True
        estimated_tokens = self._estimate_tokens(stripped)
        safe_budget = min(
            self._safe_output_budget(self._content_max_tokens(stage)),
            4800 if stage == WorkflowStage.FINAL_PRD else 4000,
        )
        if estimated_tokens >= int(safe_budget * 0.9):
            return True
        lower = stripped.lower()
        return any(marker in lower for marker in self.INVALID_CONTENT_MARKERS)

    def _estimate_tokens(self, text: str) -> int:
        return estimate_tokens(text)

    def _serialize_section_requirement(self, node: SectionNode) -> dict[str, Any]:
        return {
            "heading": node.heading,
            "goal": node.goal,
            "must_cover": list(node.must_cover),
            "needs_expand": node.needs_expand,
            "children": [self._serialize_section_requirement(child) for child in node.children],
        }

    def _deserialize_section_requirement(self, payload: dict[str, Any]) -> SectionNode:
        return SectionNode(
            heading=repair_text_encoding(str(payload.get("heading", ""))),
            goal=repair_text_encoding(str(payload.get("goal", ""))),
            must_cover=[repair_text_encoding(str(item)) for item in payload.get("must_cover", [])],
            estimated_tokens=int(payload.get("estimated_tokens", 1200) or 1200),
            needs_expand=bool(payload.get("needs_expand", False)),
        )

    def _generate_leaf_fallback_content(self, node: SectionNode) -> str:
        lines: list[str] = []
        goal = repair_text_encoding(node.goal).strip()
        if goal:
            lines.append(goal)
        items = node.must_cover or [node.heading]
        for index, item in enumerate(items, start=1):
            normalized = repair_text_encoding(str(item)).strip() or node.heading
            lines.append(f"{index}. {normalized}: keep this point within the current section boundary and cover it concisely.")
        return "\n".join(lines).strip()

    def _compose_section(self, heading: str, body: str, depth: int) -> str:
        heading_prefix = "#" * min(depth + 1, 6)
        return f"{heading_prefix} {heading}\n\n{body.strip()}".strip()

    def _trace_name(
        self,
        stage: WorkflowStage,
        kind: str,
        path_indices: list[int],
        heading: str,
        attempt: int,
    ) -> str:
        path_part = "_".join(str(item) for item in path_indices)
        slug = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "_", heading).strip("_")
        if not slug:
            slug = "section"
        return f"{stage.value}_{kind}_{path_part}_{slug}_attempt_{attempt}"
