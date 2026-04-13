from __future__ import annotations

import json
from difflib import SequenceMatcher
from pathlib import Path
import re
from typing import Any, TYPE_CHECKING

from writeprd.models import (
    FrameworkSectionNode,
    RootFrameworkOutput,
    RootSectionSpec,
    SectionNode,
    StageOverviewOutput,
    TaskState,
    TemplateDecision,
    WorkflowStage,
)
from writeprd.stage_catalog import STAGE_DEFINITIONS, StageDefinition
from writeprd.utils import repair_text_encoding

if TYPE_CHECKING:
    from writeprd.workflow import ApplicationServices


class WorkflowValidationMixin:
    TOPIC_SIMILARITY_THRESHOLD = 0.72
    SIBLING_DUPLICATE_THRESHOLD = 0.8
    SIBLING_DUPLICATE_COMBINED_THRESHOLD = 0.75
    TOPIC_STOPWORDS = {
        "系统",
        "模块",
        "设计",
        "方案",
        "流程",
        "功能",
        "章节",
        "内容",
        "说明",
        "描述",
        "定义",
        "覆盖",
        "负责",
        "核心",
        "正文",
        "当前",
        "节点",
        "目标",
        "详细",
        "总览",
        "总体",
        "阶段",
        "项目",
        "roadmap",
        "prd",
        "mvp",
    }
    INVALID_SECTION_HEADINGS = {"其他", "其它", "补充", "待补充", "未分类", "misc", "other", "tbd"}
    INVALID_CONTENT_MARKERS = {"待补充", "此处略", "todo", "tbd", "coming soon"}
    MAX_SECTION_DEPTH = 4
    MAX_SECTION_CHILDREN = 8

    services: ApplicationServices

    def _record_stage_validation_warning(
        self,
        state: TaskState | None,
        stage: WorkflowStage | None,
        *,
        rule: str,
        node_heading: str,
        summary: str,
        parent_heading: str | None = None,
        trace_dir: Path | None = None,
    ) -> None:
        if state is None or stage is None:
            return
        warnings_by_stage = state.metadata.setdefault("stage_validation_warnings", {})
        warnings = warnings_by_stage.setdefault(stage.value, [])
        warning = {
            "rule": rule,
            "node_heading": node_heading,
            "parent_heading": parent_heading,
            "summary": summary,
            "trace_path": str(trace_dir / "validation.json") if trace_dir is not None else "",
        }
        key = (rule, node_heading, parent_heading or "", summary)
        for existing in warnings:
            existing_key = (
                existing.get("rule", ""),
                existing.get("node_heading", ""),
                existing.get("parent_heading") or "",
                existing.get("summary", ""),
            )
            if existing_key == key:
                if not existing.get("trace_path") and warning["trace_path"]:
                    existing["trace_path"] = warning["trace_path"]
                return
        warnings.append(warning)

    def _validate_root_framework(
        self,
        definition: StageDefinition,
        overview_summary: str,
        framework: RootFrameworkOutput,
        trace_dir: Path | None,
        state: TaskState | None = None,
    ) -> None:
        sections = self._framework_sections_to_section_nodes(framework.sections)
        self._validate_section_nodes(sections, definition.stage, depth=1, parent_heading=None)
        self._validate_template_decisions(
            definition,
            overview_summary,
            sections,
            framework.template_decisions,
            trace_dir,
            state=state,
        )

    def _framework_sections_to_section_nodes(self, sections: list[FrameworkSectionNode]) -> list[SectionNode]:
        return [
            SectionNode(
                heading=section.heading,
                goal=section.goal,
                must_cover=list(section.must_cover),
                estimated_tokens=section.estimated_tokens,
                needs_expand=section.needs_expand,
            )
            for section in sections
        ]

    def _validate_template_decisions(
        self,
        definition: StageDefinition,
        overview_summary: str,
        sections: list[SectionNode],
        decisions: list[TemplateDecision],
        trace_dir: Path | None,
        state: TaskState | None = None,
    ) -> None:
        from writeprd.workflow import RetryableWorkflowError

        if not decisions:
            self._write_validation_trace(
                trace_dir,
                {"rule": "template_decisions", "failed_rule": "missing template decisions"},
            )
            raise RetryableWorkflowError("missing template decisions for root framework")

        template_specs = definition.suggested_root_sections
        template_index = {self._heading_key(item.heading): idx for idx, item in enumerate(template_specs)}
        template_spec_map = {self._heading_key(item.heading): item for item in template_specs}
        actual_map = {self._heading_key(item.heading): item for item in sections}
        decision_payloads: list[dict[str, Any]] = []
        accounted_templates: set[str] = set()
        kept_template_keys: set[str] = set()
        added_sections: list[str] = []
        removed_sections: list[str] = []
        kept_positions: list[int] = []
        required_matches: list[str] = []
        stage_keywords = self._extract_topic_keywords(
            heading=" ".join(spec.heading for spec in template_specs),
            goal=overview_summary,
            must_cover=[item for spec in template_specs for item in spec.must_cover],
        )

        for decision in decisions:
            action = decision.action.strip().lower()
            section_heading = decision.section_heading.strip()
            based_on = decision.based_on_template_heading.strip()
            if action not in {"keep", "remove", "add"}:
                raise RetryableWorkflowError(f"invalid template decision action: '{decision.action}'")
            if not section_heading or not decision.reason.strip():
                raise RetryableWorkflowError("template decision is missing section_heading or reason")

            payload = {
                "action": action,
                "section_heading": section_heading,
                "based_on_template_heading": based_on,
                "reason": decision.reason,
            }
            decision_payloads.append(payload)

            if action == "add":
                if based_on:
                    template_key = self._match_template_heading(template_specs, based_on)
                    if template_key is None:
                        raise RetryableWorkflowError(
                            f"added root section '{section_heading}' references unknown template heading '{based_on}'"
                        )
                    accounted_templates.add(template_key)
                if self._heading_key(section_heading) not in actual_map:
                    raise RetryableWorkflowError(
                        f"template decision references missing added root section '{section_heading}'"
                    )
                added_sections.append(section_heading)
                added_node = actual_map[self._heading_key(section_heading)]
                added_keywords = self._extract_topic_keywords(
                    added_node.heading,
                    added_node.goal,
                    added_node.must_cover,
                )
                if stage_keywords and not (added_keywords & stage_keywords):
                    self._write_validation_trace(
                        trace_dir,
                        {
                            "rule": "template_decisions",
                            "failed_rule": "off-topic added section",
                            "template_decisions": decision_payloads,
                            "added_section": section_heading,
                        },
                    )
                    raise RetryableWorkflowError(f"off-topic added root section: '{section_heading}'")
                continue

            template_heading = based_on or section_heading
            template_key = self._match_template_heading(template_specs, template_heading)
            if template_key is None:
                raise RetryableWorkflowError(f"unknown template heading in decision: '{template_heading}'")
            accounted_templates.add(template_key)
            if template_spec_map[template_key].heading in definition.required_root_sections and action == "remove":
                self._write_validation_trace(
                    trace_dir,
                    {
                        "rule": "template_decisions",
                        "failed_rule": "removed required root section",
                        "template_decisions": decision_payloads,
                    },
                )
                raise RetryableWorkflowError("invalid recursive structure: missing required root sections")
            if action == "remove":
                removed_sections.append(template_spec_map[template_key].heading)
                continue
            kept_template_keys.add(template_key)
            kept_positions.append(template_index[template_key])
            if self._heading_key(section_heading) not in actual_map:
                raise RetryableWorkflowError(
                    f"template decision references missing kept root section '{section_heading}'"
                )

        missing_template_decisions = [
            spec.heading for spec in template_specs if self._heading_key(spec.heading) not in accounted_templates
        ]
        if missing_template_decisions:
            self._write_validation_trace(
                trace_dir,
                {
                    "rule": "template_decisions",
                    "failed_rule": "missing template decisions",
                    "missing_template_sections": missing_template_decisions,
                    "template_decisions": decision_payloads,
                },
            )
            raise RetryableWorkflowError(
                f"missing template decisions for sections: {', '.join(missing_template_decisions)}"
            )

        for required in definition.required_root_sections:
            required_key = self._match_template_heading(template_specs, required)
            if required_key is None:
                continue
            if required_key in kept_template_keys:
                required_matches.append(required)
                continue
            if required_key not in actual_map and not any(self._heading_matches_required(section.heading, required) for section in sections):
                self._write_validation_trace(
                    trace_dir,
                    {
                        "rule": "template_decisions",
                        "failed_rule": "missing required root sections",
                        "required_root_sections": definition.required_root_sections,
                        "template_decisions": decision_payloads,
                    },
                )
                raise RetryableWorkflowError("invalid recursive structure: missing required root sections")
            required_matches.append(required)

        if kept_positions != sorted(kept_positions):
            self._write_validation_trace(
                trace_dir,
                {
                    "rule": "template_decisions",
                    "status": "passed_with_warnings",
                    "failed_rule": "template order mismatch",
                    "warning": "template order mismatch - LLM reordered sections, keeping as-is",
                    "kept_positions": kept_positions,
                    "expected_sorted": sorted(kept_positions),
                    "template_decisions": decision_payloads,
                },
            )
            self._record_stage_validation_warning(
                state,
                definition.stage,
                rule="template_order",
                node_heading="root",
                summary=(
                    f"LLM reordered kept root sections: positions {kept_positions} vs expected {sorted(kept_positions)}."
                ),
                trace_dir=trace_dir,
            )
            return

        self._write_validation_trace(
            trace_dir,
            {
                "rule": "template_decisions",
                "status": "passed",
                "matched_required_sections": required_matches,
                "added_sections": added_sections,
                "removed_sections": removed_sections,
                "template_decisions": decision_payloads,
            },
        )

    def _heading_matches_required(self, actual: str, expected: str) -> bool:
        normalized_actual = self._normalize_topic_text(actual).replace(" ", "")
        normalized_expected = self._normalize_topic_text(expected).replace(" ", "")
        if not normalized_actual or not normalized_expected:
            return False
        if normalized_actual == normalized_expected:
            return True
        if normalized_actual in normalized_expected or normalized_expected in normalized_actual:
            return True
        ratio = SequenceMatcher(None, normalized_actual, normalized_expected).ratio()
        return ratio >= self.TOPIC_SIMILARITY_THRESHOLD

    def _heading_key(self, value: str) -> str:
        return self._normalize_topic_text(value).replace(" ", "")

    def _match_template_heading(
        self,
        template_specs: list[RootSectionSpec],
        heading: str,
    ) -> str | None:
        for spec in template_specs:
            if self._heading_matches_required(heading, spec.heading):
                return self._heading_key(spec.heading)
        return None

    def _normalize_topic_text(self, text: str) -> str:
        value = repair_text_encoding(str(text or "")).lower()
        value = re.sub(r"[#*_`]+", " ", value)
        value = re.sub(r"[，。；！？、:,.!?/\\()（）\\[\\]{}\"'""''|]+", " ", value)
        value = re.sub(r"\s+", " ", value)
        return value.strip()

    def _extract_topic_keywords(
        self,
        heading: str,
        goal: str = "",
        must_cover: list[str] | None = None,
    ) -> set[str]:
        keywords: set[str] = set()
        for value in [heading, goal, *(must_cover or [])]:
            keywords.update(self._keywords_from_text(value))
        return keywords

    def _extract_content_keywords(self, content: str) -> set[str]:
        return self._keywords_from_text(content)

    def _keywords_from_text(self, text: str) -> set[str]:
        normalized = self._normalize_topic_text(text)
        if not normalized:
            return set()
        keywords: set[str] = set()
        for token in re.findall(r"[a-z0-9][a-z0-9_-]{1,}", normalized):
            if token not in self.TOPIC_STOPWORDS:
                keywords.add(token)
        for chunk in re.findall(r"[\u4e00-\u9fff]{2,}", normalized):
            if 2 <= len(chunk) <= 6 and chunk not in self.TOPIC_STOPWORDS:
                keywords.add(chunk)
            if len(chunk) >= 2:
                for size in range(2, min(len(chunk), 6) + 1):
                    for index in range(0, len(chunk) - size + 1):
                        gram = chunk[index : index + size]
                        if gram not in self.TOPIC_STOPWORDS:
                            keywords.add(gram)
        return keywords

    def _calculate_keyword_coverage(self, required_keywords: set[str], actual_keywords: set[str]) -> float:
        if not required_keywords:
            return 1.0
        return len(required_keywords & actual_keywords) / len(required_keywords)

    def _normalize_heading_for_similarity(self, text: str) -> str:
        normalized = self._normalize_topic_text(text).replace(" ", "")
        if not normalized:
            return ""
        reduced = normalized
        for stopword in sorted(self.TOPIC_STOPWORDS, key=len, reverse=True):
            normalized_stopword = self._normalize_topic_text(stopword).replace(" ", "")
            if normalized_stopword:
                reduced = reduced.replace(normalized_stopword, "")
        return reduced or normalized

    def _validate_parent_child_topic(
        self,
        parent: SectionNode,
        children: list[SectionNode],
        trace_dir: Path | None,
        state: TaskState | None = None,
        stage: WorkflowStage | None = None,
    ) -> None:
        from writeprd.workflow import RetryableWorkflowError

        parent_keywords = self._extract_topic_keywords(parent.heading, parent.goal, parent.must_cover)
        child_payloads: list[dict[str, Any]] = []
        mismatched_children: list[dict[str, Any]] = []
        for child in children:
            child_keywords = self._extract_topic_keywords(child.heading, child.goal, child.must_cover)
            overlap = sorted(parent_keywords & child_keywords)
            similarity = SequenceMatcher(
                None,
                self._normalize_topic_text(parent.heading),
                self._normalize_topic_text(child.heading),
            ).ratio()
            child_payloads.append(
                {
                    "heading": child.heading,
                    "keywords": sorted(child_keywords),
                    "parent_overlap": overlap,
                    "heading_similarity": similarity,
                }
            )
            if parent_keywords and not overlap and similarity < self.TOPIC_SIMILARITY_THRESHOLD:
                mismatched_children.append(
                    {
                        "child_heading": child.heading,
                        "heading_similarity": similarity,
                    }
                )

        for index, current in enumerate(children):
            current_keywords = self._extract_topic_keywords(current.heading, current.goal, current.must_cover)
            for sibling in children[index + 1 :]:
                sibling_keywords = self._extract_topic_keywords(sibling.heading, sibling.goal, sibling.must_cover)
                heading_similarity = SequenceMatcher(
                    None,
                    self._normalize_heading_for_similarity(current.heading),
                    self._normalize_heading_for_similarity(sibling.heading),
                ).ratio()
                union = current_keywords | sibling_keywords
                keyword_overlap = len(current_keywords & sibling_keywords) / len(union) if union else 0.0
                combined_score = (0.6 * heading_similarity) + (0.4 * keyword_overlap)
                goal_similarity = 0.0
                if 0.7 <= combined_score < 0.8:
                    goal_similarity = SequenceMatcher(
                        None,
                        self._normalize_topic_text(current.goal),
                        self._normalize_topic_text(sibling.goal),
                    ).ratio()
                    if goal_similarity < 0.6:
                        self._record_stage_validation_warning(
                            state,
                            stage,
                            rule="sibling_duplicate",
                            node_heading=current.heading,
                            parent_heading=parent.heading,
                            summary=(
                                f"Sibling sections '{current.heading}' and '{sibling.heading}' look similar by heading, "
                                f"but goals differ enough to keep both."
                            ),
                            trace_dir=trace_dir,
                        )
                        continue
                if combined_score >= self.SIBLING_DUPLICATE_COMBINED_THRESHOLD:
                    self._write_validation_trace(
                        trace_dir,
                        {
                            "rule": "sibling_duplicate",
                            "status": "retry",
                            "left_heading": current.heading,
                            "right_heading": sibling.heading,
                            "combined_score": combined_score,
                            "heading_similarity": heading_similarity,
                            "keyword_overlap": keyword_overlap,
                            "goal_similarity": goal_similarity,
                        },
                    )
                    raise RetryableWorkflowError(
                        f"sibling sections appear duplicated under '{parent.heading}': "
                        f"'{current.heading}' vs '{sibling.heading}' "
                        f"(combined={combined_score:.3f}, heading_sim={heading_similarity:.3f}, "
                        f"kw_overlap={keyword_overlap:.3f}, goal_sim={goal_similarity:.3f})"
                    )

        if mismatched_children:
            payload = {
                "rule": "parent_child_topic",
                "status": "passed_with_warnings",
                "parent_keywords": sorted(parent_keywords),
                "child_keywords": child_payloads,
                "mismatched_children": mismatched_children,
                "warnings": [
                    f"child '{item['child_heading']}' is weakly aligned with parent topic"
                    for item in mismatched_children
                ],
            }
            self._write_validation_trace(trace_dir, payload)
            for item in mismatched_children:
                self._record_stage_validation_warning(
                    state,
                    stage,
                    rule="parent_child_topic",
                    node_heading=item["child_heading"],
                    parent_heading=parent.heading,
                    summary=f"Child section is weakly aligned with parent topic '{parent.heading}'.",
                    trace_dir=trace_dir,
                )
            return
        self._write_validation_trace(
            trace_dir,
            {
                "rule": "parent_child_topic",
                "status": "passed",
                "parent_keywords": sorted(parent_keywords),
                "child_keywords": child_payloads,
            },
        )

    def _validate_section_coverage(
        self,
        parent: SectionNode,
        children: list[SectionNode],
        trace_dir: Path | None,
        state: TaskState | None = None,
        stage: WorkflowStage | None = None,
    ) -> None:
        coverage_targets = self._extract_topic_keywords("", "", parent.must_cover)
        if not coverage_targets:
            coverage_targets = self._extract_topic_keywords(parent.heading, parent.goal, [])
        child_keywords: set[str] = set()
        for child in children:
            child_keywords.update(self._extract_topic_keywords(child.heading, child.goal, child.must_cover))
        coverage_ratio = self._calculate_keyword_coverage(coverage_targets, child_keywords)
        threshold = 1.0 if 1 <= len(coverage_targets) <= 3 else 0.7
        if coverage_targets and coverage_ratio < threshold:
            payload = {
                "rule": "section_coverage",
                "status": "passed_with_warnings",
                "failed_rule": "insufficient section coverage",
                "parent_keywords": sorted(coverage_targets),
                "child_keywords": sorted(child_keywords),
                "coverage_ratio": coverage_ratio,
                "warnings": [
                    f"children of '{parent.heading}' do not fully cover the parent requirements"
                ],
            }
            self._write_validation_trace(trace_dir, payload)
            self._record_stage_validation_warning(
                state,
                stage,
                rule="section_coverage",
                node_heading=parent.heading,
                summary=f"Children do not fully cover the requirements of '{parent.heading}' (coverage_ratio={coverage_ratio:.3f}).",
                trace_dir=trace_dir,
            )
            return
        self._write_validation_trace(
            trace_dir,
            {
                "rule": "section_coverage",
                "status": "passed",
                "parent_keywords": sorted(coverage_targets),
                "child_keywords": sorted(child_keywords),
                "coverage_ratio": coverage_ratio,
            },
        )

    def _validate_section_nodes(
        self,
        sections: list[SectionNode],
        stage: WorkflowStage,
        depth: int,
        parent_heading: str | None,
    ) -> None:
        from writeprd.workflow import RetryableWorkflowError

        if not sections:
            raise RetryableWorkflowError("framework returned no sections")
        max_children = self.MAX_SECTION_CHILDREN
        if depth == 1:
            max_children = max(max_children, len(STAGE_DEFINITIONS[stage].suggested_root_sections))
        if len(sections) > max_children:
            raise RetryableWorkflowError(f"too many sibling sections: {len(sections)} > {max_children}")
        seen: set[str] = set()
        for section in sections:
            heading = section.heading.strip()
            if not heading:
                raise RetryableWorkflowError("section heading is empty")
            lowered = heading.lower()
            if lowered in self.INVALID_SECTION_HEADINGS:
                raise RetryableWorkflowError(f"section heading is a placeholder: '{section.heading}'")
            if lowered in seen:
                raise RetryableWorkflowError(f"duplicate sibling section heading: '{section.heading}'")
            seen.add(lowered)
            if parent_heading and lowered == parent_heading.strip().lower():
                raise RetryableWorkflowError(f"child section heading duplicates parent heading: '{section.heading}'")
            if section.children:
                if depth >= self.MAX_SECTION_DEPTH:
                    raise RetryableWorkflowError("section expansion exceeded recursion limit")
                self._validate_section_nodes(section.children, stage, depth + 1, section.heading)

    def _ensure_shallow_sections(self, sections: list[SectionNode]) -> None:
        from writeprd.workflow import RetryableWorkflowError

        for section in sections:
            if section.children:
                raise RetryableWorkflowError(
                    f"framework node '{section.heading}' must be shallow and may not include nested children"
                )

    def _validate_framework_children(
        self,
        node: SectionNode,
        children: list[SectionNode],
        stage: WorkflowStage,
        depth: int,
        trace_dir: Path | None = None,
        state: TaskState | None = None,
    ) -> None:
        from writeprd.workflow import WorkflowError

        if depth >= self.MAX_SECTION_DEPTH:
            raise WorkflowError("section expansion exceeded recursion limit")
        self._ensure_shallow_sections(children)
        self._validate_section_nodes(children, stage, depth + 1, node.heading)
        self._validate_parent_child_topic(node, children, trace_dir, state=state, stage=stage)
        self._validate_section_coverage(node, children, trace_dir, state=state, stage=stage)

    def _validate_leaf_topic_coverage(
        self,
        node: SectionNode,
        content: str,
        trace_dir: Path | None = None,
        state: TaskState | None = None,
        stage: WorkflowStage | None = None,
        parent_heading: str | None = None,
    ) -> None:
        from writeprd.workflow import WorkflowError

        stripped = content.strip()
        if not stripped:
            self._write_validation_trace(
                trace_dir,
                {
                    "rule": "leaf_topic_coverage",
                    "status": "failed",
                    "failed_rule": "empty content",
                    "node_heading": node.heading,
                },
            )
            raise WorkflowError("invalid recursive structure")
        lowered = stripped.lower()
        if any(marker in lowered for marker in self.INVALID_CONTENT_MARKERS):
            self._write_validation_trace(
                trace_dir,
                {
                    "rule": "leaf_topic_coverage",
                    "status": "failed",
                    "failed_rule": "invalid content marker",
                    "node_heading": node.heading,
                    "content_preview": stripped[:200],
                },
            )
            raise WorkflowError("invalid recursive structure")
        if stripped.endswith("..."):
            self._write_validation_trace(
                trace_dir,
                {
                    "rule": "leaf_topic_coverage",
                    "status": "failed",
                    "failed_rule": "truncated content",
                    "node_heading": node.heading,
                    "content_preview": stripped[:200],
                },
            )
            raise WorkflowError("invalid recursive structure")
        node_keywords = self._extract_topic_keywords(node.heading, node.goal, node.must_cover)
        content_keywords = self._extract_content_keywords(stripped)
        must_cover_keywords = self._extract_topic_keywords("", "", node.must_cover)
        effective_keywords = must_cover_keywords or node_keywords
        keyword_matches = sorted(effective_keywords & content_keywords)
        minimum_matches = min(1, len(effective_keywords)) if effective_keywords else 0
        must_cover_ratio = self._calculate_keyword_coverage(must_cover_keywords, content_keywords)
        must_cover_items = [self._normalize_topic_text(item) for item in node.must_cover if self._normalize_topic_text(item)]
        matched_must_cover_items = [
            item
            for item in must_cover_items
            if self._content_covers_requirement_item(item, stripped, content_keywords)
        ]
        explicit_must_cover_items = [
            item
            for item in must_cover_items
            if self._content_explicitly_covers_requirement_item(item, stripped)
        ]
        item_coverage_ratio = (
            len(matched_must_cover_items) / len(must_cover_items)
            if must_cover_items
            else 1.0
        )
        explicit_item_coverage_ratio = (
            len(explicit_must_cover_items) / len(must_cover_items)
            if must_cover_items
            else 1.0
        )
        must_cover_threshold = 1.0 if len(must_cover_items) == 1 else 0.5 if 1 < len(must_cover_items) <= 3 else 0.4
        explicit_structure_passed = bool(must_cover_items) and explicit_item_coverage_ratio >= 1.0
        topic_match_passed = len(keyword_matches) >= minimum_matches and (
            not must_cover_items or item_coverage_ratio >= must_cover_threshold
        )
        warnings: list[str] = []
        if must_cover_items and not explicit_structure_passed:
            warnings.append("content does not explicitly expand all must_cover items")
        if not explicit_structure_passed and not topic_match_passed:
            warnings.append("content coverage relies on weak topic matching")
        payload = {
            "rule": "leaf_topic_coverage",
            "node_heading": node.heading,
            "node_keywords": sorted(node_keywords),
            "content_keywords": sorted(content_keywords),
            "matched_keywords": keyword_matches,
            "must_cover_keywords": sorted(must_cover_keywords),
            "coverage_ratio": must_cover_ratio,
            "must_cover_items": must_cover_items,
            "matched_must_cover_items": matched_must_cover_items,
            "item_coverage_ratio": item_coverage_ratio,
            "explicit_must_cover_items": explicit_must_cover_items,
            "explicit_item_coverage_ratio": explicit_item_coverage_ratio,
        }
        if node_keywords and not keyword_matches and not explicit_must_cover_items and len(stripped) < 20:
            payload["status"] = "failed"
            payload["failed_rule"] = "leaf content is obviously off-topic"
            self._write_validation_trace(trace_dir, payload)
            raise WorkflowError("invalid recursive structure: leaf content is obviously off-topic")
        if warnings:
            payload["status"] = "passed_with_warnings"
            payload["warnings"] = warnings
            for warning in warnings:
                self._record_stage_validation_warning(
                    state,
                    stage,
                    rule="leaf_topic_coverage",
                    node_heading=node.heading,
                    parent_heading=parent_heading,
                    summary=warning,
                    trace_dir=trace_dir,
                )
        else:
            payload["status"] = "passed"
        self._write_validation_trace(trace_dir, payload)

    def _content_covers_requirement_item(
        self,
        normalized_item: str,
        content: str,
        content_keywords: set[str],
    ) -> bool:
        if not normalized_item:
            return False
        normalized_content = self._normalize_topic_text(content)
        if normalized_item in normalized_content:
            return True
        item_keywords = self._keywords_from_text(normalized_item)
        if not item_keywords:
            return False
        return self._calculate_keyword_coverage(item_keywords, content_keywords) >= 0.35

    def _content_explicitly_covers_requirement_item(self, normalized_item: str, content: str) -> bool:
        if not normalized_item:
            return False
        normalized_segments = [
            self._normalize_topic_text(segment)
            for segment in re.split(r"(?:\r?\n){2,}|\r?\n", content)
            if segment.strip()
        ]
        return any(normalized_item in segment for segment in normalized_segments)

    def _write_validation_trace(self, trace_dir: Path | None, payload: dict[str, Any]) -> None:
        if trace_dir is None:
            return
        trace_dir.mkdir(parents=True, exist_ok=True)
        (trace_dir / "validation.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
