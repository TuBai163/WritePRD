from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from writeprd.artifacts import ArtifactManager
from writeprd.config import ConfigBundle
from writeprd.models import RootSectionSpec, SectionNode, StageRevisionRequest, StageSnapshot, TaskState, WorkflowStage
from writeprd.stage_catalog import STAGE_DEFINITIONS
from writeprd.utils import is_garbled_text, repair_text_encoding


class ContextBuilder:
    def __init__(self, config: ConfigBundle, artifacts: ArtifactManager) -> None:
        self.config = config
        self.artifacts = artifacts

    def build_stage_context(self, state: TaskState) -> str:
        task_dir = self.artifacts.task_dir(state.task_id)
        sections: list[str] = []
        is_requirement_stage = state.current_stage in {None, WorkflowStage.REQUIREMENT_UNDERSTANDING}

        requirement = repair_text_encoding(str(state.metadata.get("initial_requirement", "")))
        if requirement and is_requirement_stage:
            sections.append(f"# Initial Requirement\n{requirement}")

        reference_documents = state.metadata.get("reference_documents", [])
        if reference_documents and is_requirement_stage:
            refs = []
            for item in reference_documents:
                refs.append(
                    "\n".join(
                        [
                            f"## {item['name']}",
                            f"- source: {item['path']}",
                            f"- mode: {item['mode']}",
                            f"- estimated_tokens: {item['estimated_tokens']}",
                            repair_text_encoding(str(item["content"])),
                        ]
                    )
                )
            sections.append("# Reference Documents\n" + "\n\n".join(refs))

        feedback_history = state.metadata.get("feedback_history", [])
        if feedback_history:
            sections.append(
                "# User Feedback\n"
                + "\n".join(f"- {repair_text_encoding(str(item['text']))}" for item in feedback_history)
            )

        summaries = self.artifacts.read_text(task_dir / "stage_summaries.md")
        if summaries:
            sections.append("# Stage Summaries\n" + summaries)

        questions = self._format_open_questions(state)
        if questions:
            sections.append("# Open Questions\n" + questions)

        research = self._format_research_findings(state)
        if research:
            sections.append("# Research Findings\n" + research)

        memory = self._load_memory_sections()
        if memory:
            sections.append("# Long-term Memory\n" + "\n\n".join(memory))

        stage_order = list(STAGE_DEFINITIONS.keys())
        current_index = stage_order.index(state.current_stage) if state.current_stage in stage_order else -1
        if current_index > 0:
            previous_definition = STAGE_DEFINITIONS[stage_order[current_index - 1]]
            artifact_path = task_dir / previous_definition.artifact_filename
            if artifact_path.exists():
                sections.append(
                    f"# Previous Stage Artifact {previous_definition.artifact_filename}\n"
                    f"{repair_text_encoding(artifact_path.read_text(encoding='utf-8'))}"
                )

        return "\n\n".join(sections).strip()

    def build_overview_context(self, state: TaskState, stage: WorkflowStage) -> str:
        confirmed_decisions = self._extract_key_facts(state)
        payload = {
            "task_id": state.task_id,
            "stage": stage.value,
            "initial_requirement": self._clean_text(state.metadata.get("initial_requirement", ""), 4000),
            "reference_documents": self._summarize_reference_documents(state.metadata.get("reference_documents", [])),
            "confirmed_decisions": confirmed_decisions,
            "user_supplements": self._extract_net_supplements(state, confirmed_decisions),
            "open_questions": self._collect_open_questions(state),
            "research_findings": self._summarize_research_findings(state, stage),
            "long_term_memory": self._summarize_memory(),
            "prior_stage_summaries": self._collect_prior_stage_summaries(state, stage),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def build_framework_context(
        self,
        state: TaskState,
        stage: WorkflowStage,
        overview_summary: str,
        parent_chain: list[SectionNode],
        node: SectionNode | RootSectionSpec | None = None,
        suggested_root_sections: list[RootSectionSpec] | None = None,
        correction_hint: str | None = None,
    ) -> str:
        payload = {
            "task_id": state.task_id,
            "stage": stage.value,
            "overview_summary": self._clean_text(overview_summary, 1200),
            "initial_requirement": self._clean_text(state.metadata.get("initial_requirement", ""), 2500),
            "current_node": self._serialize_node_like(node),
            "parent_chain": [self._serialize_node_like(item) for item in parent_chain],
            "suggested_root_sections": [item.model_dump(mode="json") for item in suggested_root_sections or []],
            "required_root_sections": STAGE_DEFINITIONS[stage].required_root_sections,
            "prior_stage_summaries": self._collect_prior_stage_summaries(state, stage),
            "key_facts": self._extract_key_facts(state),
            "reference_documents": self._summarize_reference_documents(state.metadata.get("reference_documents", [])),
            "research_findings": self._summarize_research_findings(state, stage),
            "correction_hint": self._clean_text(correction_hint or "", 400),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def build_content_context(
        self,
        state: TaskState,
        stage: WorkflowStage,
        overview_summary: str,
        node: SectionNode,
        parent_chain: list[SectionNode],
    ) -> str:
        payload = {
            "task_id": state.task_id,
            "stage": stage.value,
            "overview_summary": self._clean_text(overview_summary, 1200),
            "current_node": self._serialize_node_like(node),
            "parent_chain": [self._serialize_node_like(item) for item in parent_chain],
            "prior_stage_summaries": self._collect_prior_stage_summaries(state, stage),
            "key_facts": self._extract_key_facts(state),
            "reference_documents": self._summarize_reference_documents(state.metadata.get("reference_documents", [])),
            "research_findings": self._summarize_research_findings(state, stage),
            "recent_feedback": self._summarize_feedback(state.metadata.get("feedback_history", []), limit=3),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def build_overview_revision_context(
        self,
        state: TaskState,
        stage: WorkflowStage,
        snapshot: StageSnapshot,
        revision_request: StageRevisionRequest,
    ) -> str:
        payload = {
            "task_id": state.task_id,
            "stage": stage.value,
            "initial_requirement": self._clean_text(state.metadata.get("initial_requirement", ""), 2500),
            "previous_overview": {
                "title": self._clean_text(snapshot.title, 200),
                "summary": self._clean_text(snapshot.summary, 800),
                "assumptions": [self._clean_text(item, 160) for item in snapshot.assumptions[:8]],
                "risks": [self._clean_text(item, 160) for item in snapshot.risks[:8]],
            },
            "revision_request": revision_request.model_dump(mode="json"),
            "confirmed_decisions": self._extract_key_facts(state),
            "user_supplements": self._extract_net_supplements(state, self._extract_key_facts(state)),
            "research_findings": self._summarize_research_findings(state, stage),
            "prior_stage_summaries": self._collect_prior_stage_summaries(state, stage),
            "reference_documents": self._summarize_reference_documents(state.metadata.get("reference_documents", [])),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def build_content_revision_context(
        self,
        state: TaskState,
        stage: WorkflowStage,
        overview_summary: str,
        node: SectionNode,
        parent_chain: list[SectionNode],
        snapshot: StageSnapshot,
        revision_request: StageRevisionRequest,
    ) -> str:
        payload = {
            "task_id": state.task_id,
            "stage": stage.value,
            "overview_summary": self._clean_text(overview_summary, 1200),
            "current_node": self._serialize_node_like(node),
            "parent_chain": [self._serialize_node_like(item) for item in parent_chain],
            "previous_section_content": self._clean_text(snapshot.section_contents.get(node.heading, ""), 3200),
            "revision_request": revision_request.model_dump(mode="json"),
            "key_facts": self._extract_key_facts(state),
            "reference_documents": self._summarize_reference_documents(state.metadata.get("reference_documents", [])),
            "research_findings": self._summarize_research_findings(state, stage),
            "recent_feedback": self._summarize_feedback(state.metadata.get("feedback_history", []), limit=3),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def _format_open_questions(self, state: TaskState) -> str:
        questions = state.metadata.get("open_questions", [])
        if not questions:
            return ""
        open_items = [item for item in questions if item.get("status") == "OPEN"]
        answered_items = [item for item in questions if item.get("status") != "OPEN"]
        sections: list[str] = []
        if open_items:
            lines = ["## Still Open"]
            for item in open_items:
                lines.extend(
                    [
                        f"- {item['question_id']}: {item['question']}",
                        f"  impact: {item.get('impact', '')}",
                        f"  default_assumption: {item.get('default_assumption') or 'none'}",
                    ]
                )
            sections.append("\n".join(lines))
        if answered_items:
            lines = ["## Already Answered"]
            for item in answered_items:
                answer_summary = self._clean_text(item.get("resolved_by_feedback") or "answered previously", 160)
                lines.extend(
                    [
                        f"- {item['question_id']}: {item['question']}",
                        f"  answer_summary: {answer_summary}",
                    ]
                )
            sections.append("\n".join(lines))
        return "\n\n".join(sections)

    def _format_research_findings(self, state: TaskState) -> str:
        current_stage = state.current_stage.value if state.current_stage else None
        if not current_stage:
            return ""
        findings = [
            item
            for item in state.metadata.get("research_findings", [])
            if item.get("stage") == current_stage
        ]
        if not findings:
            return ""
        lines = []
        for item in findings[-5:]:
            lines.extend(
                [
                    f"- {item.get('query', '')}",
                    f"  recommendation: {item.get('recommendation') or 'none'}",
                    f"  reasoning_summary: {self._clean_text(item.get('reasoning_summary', ''), 200) or 'none'}",
                ]
            )
        return "\n".join(lines)

    def build_review_context(self, state: TaskState, artifact_text: str) -> str:
        current_stage = state.current_stage.value if state.current_stage else None
        return json.dumps(
            {
                "task_id": state.task_id,
                "status": state.status.value,
                "current_stage": current_stage,
                "artifact": artifact_text,
                "current_stage_requirements": state.metadata.get("stage_section_requirements", {}).get(current_stage, []),
                "current_stage_validation_warnings": state.metadata.get("stage_validation_warnings", {}).get(current_stage, []),
                "feedback_history": state.metadata.get("feedback_history", []),
                "stage_summaries": state.metadata.get("stage_summaries", []),
                "open_questions": state.metadata.get("open_questions", []),
                "research_findings": self._summarize_research_findings(state, state.current_stage),
                "reference_documents": state.metadata.get("reference_documents", []),
            },
            ensure_ascii=False,
            default=str,
            indent=2,
        )

    def _collect_prior_stage_summaries(self, state: TaskState, stage: WorkflowStage) -> list[dict[str, Any]]:
        stage_order = list(STAGE_DEFINITIONS.keys())
        stage_index = stage_order.index(stage)
        ordered_allowed = [item.value for item in stage_order[:stage_index]]
        latest_by_stage: dict[str, dict[str, Any]] = {}
        for item in state.metadata.get("stage_summaries", []):
            stage_name = str(item.get("stage", ""))
            if stage_name not in ordered_allowed:
                continue
            latest_by_stage[stage_name] = {
                "stage": stage_name,
                "summary": self._clean_text(item.get("summary", ""), 600),
                "assumptions": [self._clean_text(value, 160) for value in item.get("assumptions", [])[:5]],
                "risks": [self._clean_text(value, 160) for value in item.get("risks", [])[:5]],
            }
        summaries: list[dict[str, Any]] = []
        for stage_name in ordered_allowed:
            if stage_name in latest_by_stage:
                summaries.append(latest_by_stage[stage_name])
        return summaries

    def _summarize_reference_documents(self, docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        summarized: list[dict[str, Any]] = []
        for item in docs[:5]:
            summarized.append(
                {
                    "name": self._clean_text(item.get("name", ""), 120),
                    "path": self._clean_text(item.get("path", ""), 240),
                    "mode": self._clean_text(item.get("mode", ""), 40),
                    "estimated_tokens": item.get("estimated_tokens", 0),
                    "content_summary": self._clean_text(item.get("content", ""), 800),
                }
            )
        return summarized

    def _summarize_feedback(self, feedback_history: list[dict[str, Any]], limit: int = 5) -> list[str]:
        collected: list[str] = []
        seen: set[str] = set()
        for item in reversed(feedback_history):
            text = self._clean_text(item.get("text", ""), 240)
            if not text or is_garbled_text(text) or text in seen:
                continue
            seen.add(text)
            collected.append(text)
            if len(collected) >= limit:
                break
        return list(reversed(collected))

    def _summarize_answered_questions(self, questions: list[dict[str, Any]]) -> list[dict[str, str]]:
        summarized: list[dict[str, str]] = []
        seen_answers: set[str] = set()
        for item in questions:
            if item.get("status") == "OPEN":
                continue
            question = self._clean_text(item.get("question", ""), 200)
            answer = self._clean_text(item.get("resolved_by_feedback", ""), 240)
            if not question or not answer or is_garbled_text(answer):
                continue
            if answer in seen_answers:
                for existing in summarized:
                    if existing["answer_summary"] == answer and question not in existing["question"]:
                        existing["question"] += f"；{question}"
                        break
                continue
            seen_answers.add(answer)
            summarized.append({"question": question, "answer_summary": answer})
        return summarized

    def _collect_open_questions(self, state: TaskState, limit: int = 8) -> list[dict[str, Any]]:
        questions: list[dict[str, Any]] = []
        for item in state.metadata.get("open_questions", []):
            if item.get("status") != "OPEN":
                continue
            questions.append(
                {
                    "question": self._clean_text(item.get("question", ""), 200),
                    "impact": self._clean_text(item.get("impact", ""), 200),
                    "default_assumption": self._clean_text(item.get("default_assumption", ""), 160),
                    "blocking": bool(item.get("blocking", False)),
                }
            )
            if len(questions) >= limit:
                break
        return questions

    def _summarize_research_findings(
        self,
        state: TaskState,
        stage: WorkflowStage | None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        if stage is None:
            return []
        findings: list[dict[str, Any]] = []
        for item in state.metadata.get("research_findings", []):
            if item.get("stage") != stage.value:
                continue
            findings.append(
                {
                    "query": self._clean_text(item.get("query", ""), 200),
                    "question": self._clean_text(item.get("question", ""), 200),
                    "recommendation": self._clean_text(item.get("recommendation", ""), 240),
                    "alternatives": [self._clean_text(value, 120) for value in item.get("alternatives", [])[:4]],
                    "reasoning_summary": self._clean_text(item.get("reasoning_summary", ""), 320),
                    "source_tier": self._clean_text(item.get("source_tier", ""), 20),
                    "citations": [
                        {
                            "title": self._clean_text(citation.get("title", ""), 120),
                            "url": self._clean_text(citation.get("url", ""), 240),
                            "snippet": self._clean_text(citation.get("snippet", ""), 180),
                            "source_tier": self._clean_text(citation.get("source_tier", ""), 20),
                        }
                        for citation in item.get("citations", [])[:3]
                    ],
                }
            )
            if len(findings) >= limit:
                break
        return findings

    def _summarize_memory(self) -> list[dict[str, str]]:
        sections: list[dict[str, str]] = []
        for name in ["user_profile.md", "project_context.md", "decision_history.md", "pending_questions.md"]:
            path = self.config.memory_dir / name
            if not path.exists():
                continue
            sections.append({"name": name, "content": self._clean_text(path.read_text(encoding="utf-8"), 1200)})
        return sections

    def _load_memory_sections(self) -> list[str]:
        sections: list[str] = []
        for name in ["user_profile.md", "project_context.md", "decision_history.md", "pending_questions.md"]:
            path = self.config.memory_dir / name
            if path.exists():
                sections.append(f"## {name}\n{repair_text_encoding(path.read_text(encoding='utf-8'))}")
        return sections

    def _extract_key_facts(self, state: TaskState) -> list[str]:
        facts: list[str] = []
        seen_answers: set[str] = set()
        for item in state.metadata.get("open_questions", []):
            if item.get("status") == "OPEN":
                continue
            question = self._clean_text(item.get("question", ""), 80)
            answer = self._clean_text(item.get("resolved_by_feedback", ""), 200)
            normalized_answer = self._normalize_text(answer)
            if not question or not answer or not normalized_answer or is_garbled_text(answer) or normalized_answer in seen_answers:
                continue
            seen_answers.add(normalized_answer)
            facts.append(f"[{question}] -> {answer}")
            if len(facts) >= 10:
                break
        return facts

    def _extract_net_supplements(self, state: TaskState, confirmed_decisions: list[str]) -> list[str]:
        confirmed_corpus = " ".join(confirmed_decisions)
        supplements: list[str] = []
        for text in self._summarize_feedback(state.metadata.get("feedback_history", []), limit=12):
            if confirmed_corpus and self._text_is_subset_of(text, confirmed_corpus):
                continue
            supplements.append(text)
            if len(supplements) >= 3:
                break
        return supplements

    def _text_is_subset_of(self, fragment: str, corpus: str) -> bool:
        normalized_fragment = self._normalize_text(fragment)
        normalized_corpus = self._normalize_text(corpus)
        if not normalized_fragment or not normalized_corpus:
            return False
        if normalized_fragment in normalized_corpus:
            return True
        return len(normalized_fragment) >= 12 and normalized_fragment[:12] in normalized_corpus

    def _normalize_text(self, value: Any) -> str:
        text = self._clean_text(value, 400)
        text = text.lower()
        text = re.sub(r"[\s\u3000]+", "", text)
        return re.sub(r"[，。；！？、:,.!?/\\()（）\"'`]+", "", text)

    def _serialize_node_like(self, node: SectionNode | RootSectionSpec | None) -> dict[str, Any] | None:
        if node is None:
            return None
        if isinstance(node, RootSectionSpec):
            return node.model_dump(mode="json")
        return node.model_dump(mode="json")

    def _clean_text(self, value: Any, max_chars: int) -> str:
        text = repair_text_encoding(str(value or "")).strip().replace("\r\n", "\n")
        text = " ".join(part for part in text.split())
        if len(text) > max_chars:
            return text[: max_chars - 3] + "..."
        return text
