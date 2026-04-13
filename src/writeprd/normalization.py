from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel

from writeprd.models import (
    FrameworkSectionNode,
    RootFrameworkOutput,
    SectionContentMode,
    SectionContentOutput,
    SectionFrameworkOutput,
    SectionNode,
    StageLLMOutput,
    StageOverviewOutput,
    TemplateDecision,
)


def normalize_structured_output(schema: type[BaseModel], data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    if schema is StageLLMOutput:
        return _normalize_stage_output(data)
    if schema is StageOverviewOutput:
        return _normalize_overview_output(data)
    if schema is RootFrameworkOutput:
        return _normalize_root_framework_output(data)
    if schema is SectionFrameworkOutput:
        return _normalize_section_framework_output(data)
    if schema is SectionContentOutput:
        return _normalize_section_content_output(data)
    return data, []


def _normalize_stage_output(data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    normalized = dict(data)
    notes: list[str] = []
    normalized["title"], title_notes = _normalize_string_field(normalized.get("title"), "title")
    normalized["summary"], summary_notes = _normalize_string_field(normalized.get("summary"), "summary")
    notes.extend(title_notes)
    notes.extend(summary_notes)

    if "content" in normalized:
        content = normalized["content"]
        if isinstance(content, dict):
            normalized["content"] = _render_markdown_from_mapping(content)
            notes.append("rendered content dict to markdown string")
        elif isinstance(content, list):
            normalized["content"] = _render_markdown_from_list(content)
            notes.append("rendered content list to markdown string")
        elif not isinstance(content, str):
            normalized["content"] = str(content)
            notes.append("converted content to string")
    else:
        normalized["content"] = ""

    normalized["assumptions"], assumption_notes = _normalize_string_list_field(
        normalized.get("assumptions", []),
        "assumptions",
    )
    normalized["risks"], risk_notes = _normalize_string_list_field(normalized.get("risks", []), "risks")
    normalized["open_questions"], question_notes = _normalize_open_questions(normalized.get("open_questions", []))
    notes.extend(assumption_notes)
    notes.extend(risk_notes)
    notes.extend(question_notes)
    return normalized, notes


def _normalize_overview_output(data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    normalized = dict(data)
    notes: list[str] = []
    normalized["title"], title_notes = _normalize_string_field(normalized.get("title"), "title")
    normalized["summary"], summary_notes = _normalize_string_field(normalized.get("summary"), "summary")
    normalized["assumptions"], assumption_notes = _normalize_string_list_field(
        normalized.get("assumptions", []),
        "assumptions",
    )
    normalized["risks"], risk_notes = _normalize_string_list_field(normalized.get("risks", []), "risks")
    normalized["open_questions"], question_notes = _normalize_open_questions(normalized.get("open_questions", []))
    notes.extend(title_notes)
    notes.extend(summary_notes)
    notes.extend(assumption_notes)
    notes.extend(risk_notes)
    notes.extend(question_notes)
    return normalized, notes


def _normalize_root_framework_output(data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    normalized = dict(data)
    notes: list[str] = []
    normalized["sections"], section_notes = _normalize_framework_section_nodes(normalized.get("sections", []))
    normalized["template_decisions"], decision_notes = _normalize_template_decisions(
        normalized.get("template_decisions", []),
    )
    notes.extend(section_notes)
    notes.extend(decision_notes)
    return normalized, notes


def _normalize_section_framework_output(data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    normalized = dict(data)
    notes: list[str] = []
    normalized["children"], child_notes = _normalize_framework_section_nodes(normalized.get("children", []))
    notes.extend(child_notes)
    if not normalized["children"]:
        sections, section_notes = _normalize_framework_section_nodes(normalized.get("sections", []))
        if sections:
            normalized["children"] = sections
            notes.extend(section_notes)
            notes.append("mapped top-level sections to children for non-root framework output")
    return normalized, notes


def _normalize_section_content_output(data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    normalized = dict(data)
    notes: list[str] = []
    mode = normalized.get("mode", SectionContentMode.COMPLETE)
    if not isinstance(mode, str):
        mode = str(mode)
        notes.append("converted content mode to string")
    normalized["mode"] = mode.lower()
    normalized["content"], content_notes = _normalize_string_field(normalized.get("content", ""), "content")
    notes.extend(content_notes)
    return normalized, notes


def _normalize_template_decisions(value: Any) -> tuple[list[dict[str, Any]], list[str]]:
    notes: list[str] = []
    if value is None:
        return [], notes
    if not isinstance(value, list):
        return [], ["discarded invalid non-list template_decisions value"]
    normalized: list[dict[str, Any]] = []
    dropped = 0
    for item in value:
        if isinstance(item, TemplateDecision):
            normalized.append(item.model_dump())
            continue
        if not isinstance(item, dict):
            dropped += 1
            continue
        inferred_notes: list[str] = []
        if item.get("decision") and (item.get("action") is None and item.get("section_heading") is None):
            inferred = _infer_template_decision_from_legacy_text(item)
            item = {**item, **inferred}
            inferred_notes.extend(inferred.pop("__notes__", []))
        action, action_notes = _normalize_string_field(item.get("action"), "action")
        heading, heading_notes = _normalize_string_field(item.get("section_heading"), "section_heading")
        reason, reason_notes = _normalize_string_field(item.get("reason", ""), "reason")
        based_on, based_on_notes = _normalize_string_field(
            item.get("based_on_template_heading", ""),
            "based_on_template_heading",
        )
        normalized.append(
            {
                "action": action.lower(),
                "section_heading": heading,
                "reason": reason,
                "based_on_template_heading": based_on,
            }
        )
        notes.extend(action_notes)
        notes.extend(heading_notes)
        notes.extend(reason_notes)
        notes.extend(based_on_notes)
        notes.extend(inferred_notes)
    if dropped:
        notes.append(f"dropped {dropped} invalid template decisions")
    return normalized, notes


def _infer_template_decision_from_legacy_text(item: dict[str, Any]) -> dict[str, Any]:
    decision_text = str(item.get("decision", "")).strip()
    notes: list[str] = []
    lowered = decision_text.lower()
    action = ""
    if "新增" in decision_text or "add" in lowered:
        action = "add"
    elif "删除" in decision_text or "remove" in lowered:
        action = "remove"
    elif "修改" in decision_text or "变更" in decision_text or "rename" in lowered or "update" in lowered:
        action = "keep"
    elif "保留" in decision_text or "keep" in lowered:
        action = "keep"

    section_heading = ""
    based_on = ""
    quoted = _extract_quoted_segments(decision_text)
    if action == "add":
        if quoted:
            section_heading = quoted[0]
    elif action in {"remove", "keep"}:
        if quoted:
            based_on = quoted[0]
            section_heading = quoted[-1]
    if not section_heading and quoted:
        section_heading = quoted[-1]

    if action:
        notes.append("inferred template_decision action from legacy decision field")
    if section_heading or based_on:
        notes.append("inferred template_decision headings from legacy decision field")

    return {
        "action": action,
        "section_heading": section_heading,
        "based_on_template_heading": based_on,
        "__notes__": notes,
    }


def _extract_quoted_segments(text: str) -> list[str]:
    segments: list[str] = []
    current = ""
    in_quote = False
    for char in text:
        if char in {"'", '"', "“", "”", "‘", "’"}:
            if in_quote:
                if current.strip():
                    segments.append(current.strip())
                current = ""
                in_quote = False
            else:
                in_quote = True
                current = ""
            continue
        if in_quote:
            current += char
    return segments


def _normalize_string_field(value: Any, field_name: str) -> tuple[str, list[str]]:
    if isinstance(value, str):
        return value, []
    if value is None:
        return "", [f"defaulted missing {field_name} to empty string"]
    return str(value), [f"converted {field_name} to string"]


def _normalize_string_list_field(value: Any, field_name: str) -> tuple[list[str], list[str]]:
    notes: list[str] = []
    if value is None:
        return [], notes
    if isinstance(value, str):
        return [value], [f"wrapped {field_name} string into list"]
    if isinstance(value, list):
        converted = [item if isinstance(item, str) else str(item) for item in value]
        if converted != value:
            notes.append(f"converted non-string items in {field_name} to strings")
        return converted, notes
    return [str(value)], [f"converted {field_name} to single-item string list"]


def _normalize_open_questions(value: Any) -> tuple[list[dict[str, Any]], list[str]]:
    notes: list[str] = []
    if value is None:
        return [], notes
    if isinstance(value, str):
        return [_wrap_open_question(value)], ["wrapped single string open_question into object array"]
    if not isinstance(value, list):
        return [], ["discarded invalid non-list open_questions value"]

    normalized: list[dict[str, Any]] = []
    wrapped = 0
    dropped = 0
    for item in value:
        if isinstance(item, dict):
            normalized.append(
                {
                    "question": str(item.get("question", "")),
                    "impact": str(item.get("impact", "Need clarification before continuing")),
                    "options": item.get("options", []) if isinstance(item.get("options", []), list) else [],
                    "default_assumption": str(item.get("default_assumption", "")),
                    "blocking": bool(item.get("blocking", False)),
                }
            )
        elif isinstance(item, str):
            normalized.append(_wrap_open_question(item))
            wrapped += 1
        else:
            dropped += 1
    if wrapped:
        notes.append(f"wrapped {wrapped} string open_questions into object array")
    if dropped:
        notes.append(f"dropped {dropped} invalid open_questions items")
    return normalized, notes


def _normalize_section_nodes(value: Any) -> tuple[list[dict[str, Any]], list[str]]:
    notes: list[str] = []
    if value is None:
        return [], notes
    if not isinstance(value, list):
        return [], ["discarded invalid non-list sections value"]

    normalized: list[dict[str, Any]] = []
    dropped = 0
    for item in value:
        if isinstance(item, SectionNode):
            normalized.append(item.model_dump())
            continue
        if not isinstance(item, dict):
            dropped += 1
            continue
        heading, heading_notes = _normalize_string_field(item.get("heading"), "heading")
        goal, goal_notes = _normalize_string_field(item.get("goal", ""), "goal")
        must_cover, must_cover_notes = _normalize_string_list_field(item.get("must_cover", []), "must_cover")
        estimated_tokens = item.get("estimated_tokens", 0)
        token_notes: list[str] = []
        if not isinstance(estimated_tokens, int):
            try:
                estimated_tokens = int(estimated_tokens)
                token_notes.append("converted estimated_tokens to int")
            except (TypeError, ValueError):
                estimated_tokens = 0
                token_notes.append("defaulted invalid estimated_tokens to 0")
        raw_needs_expand = item.get("needs_expand", item.get("needs_split", False))
        if isinstance(raw_needs_expand, str):
            needs_expand = raw_needs_expand.strip().lower() in {"1", "true", "yes", "on"}
        else:
            needs_expand = bool(raw_needs_expand)
        children, child_notes = _normalize_section_nodes(item.get("children", []))
        normalized.append(
            {
                "heading": heading,
                "goal": goal,
                "must_cover": must_cover,
                "estimated_tokens": estimated_tokens,
                "needs_expand": needs_expand,
                "children": children,
            }
        )
        notes.extend(heading_notes)
        notes.extend(goal_notes)
        notes.extend(must_cover_notes)
        notes.extend(token_notes)
        notes.extend(child_notes)
    if dropped:
        notes.append(f"dropped {dropped} invalid section nodes")
    return normalized, notes


def _normalize_framework_section_nodes(value: Any) -> tuple[list[dict[str, Any]], list[str]]:
    notes: list[str] = []
    if value is None:
        return [], notes
    if not isinstance(value, list):
        return [], ["discarded invalid non-list sections value"]

    normalized: list[dict[str, Any]] = []
    dropped = 0
    for item in value:
        if isinstance(item, FrameworkSectionNode):
            normalized.append(item.model_dump())
            continue
        if isinstance(item, SectionNode):
            if item.children:
                notes.append("dropped unexpected children from framework node")
            normalized.append(
                {
                    "heading": item.heading,
                    "goal": item.goal,
                    "must_cover": list(item.must_cover),
                    "estimated_tokens": item.estimated_tokens,
                    "needs_expand": item.needs_expand,
                }
            )
            continue
        if not isinstance(item, dict):
            dropped += 1
            continue
        heading, heading_notes = _normalize_string_field(item.get("heading"), "heading")
        goal, goal_notes = _normalize_string_field(item.get("goal", ""), "goal")
        must_cover, must_cover_notes = _normalize_string_list_field(item.get("must_cover", []), "must_cover")
        estimated_tokens = item.get("estimated_tokens", 0)
        token_notes: list[str] = []
        if not isinstance(estimated_tokens, int):
            try:
                estimated_tokens = int(estimated_tokens)
                token_notes.append("converted estimated_tokens to int")
            except (TypeError, ValueError):
                estimated_tokens = 0
                token_notes.append("defaulted invalid estimated_tokens to 0")
        raw_needs_expand = item.get("needs_expand", item.get("needs_split", False))
        if isinstance(raw_needs_expand, str):
            needs_expand = raw_needs_expand.strip().lower() in {"1", "true", "yes", "on"}
        else:
            needs_expand = bool(raw_needs_expand)
        if "children" in item:
            notes.append("dropped unexpected children from framework node")
        normalized.append(
            {
                "heading": heading,
                "goal": goal,
                "must_cover": must_cover,
                "estimated_tokens": estimated_tokens,
                "needs_expand": needs_expand,
            }
        )
        notes.extend(heading_notes)
        notes.extend(goal_notes)
        notes.extend(must_cover_notes)
        notes.extend(token_notes)
    if dropped:
        notes.append(f"dropped {dropped} invalid framework section nodes")
    return normalized, notes


def _wrap_open_question(question: str) -> dict[str, Any]:
    return {
        "question": question,
        "impact": "Need clarification before continuing",
        "options": [],
        "default_assumption": "",
        "blocking": False,
    }


def _render_markdown_from_mapping(value: dict[str, Any], level: int = 2) -> str:
    lines: list[str] = []
    for key, item in value.items():
        heading_prefix = "#" * min(level, 6)
        lines.append(f"{heading_prefix} {key}")
        rendered = _render_markdown_value(item, level + 1)
        if rendered:
            lines.append(rendered)
    return "\n\n".join(part for part in lines if part).strip()


def _render_markdown_from_list(value: list[Any]) -> str:
    lines: list[str] = []
    for item in value:
        if isinstance(item, str):
            lines.append(f"- {item}")
        elif isinstance(item, dict):
            lines.append(f"- {json.dumps(item, ensure_ascii=False)}")
        else:
            lines.append(f"- {item}")
    return "\n".join(lines).strip()


def _render_markdown_value(value: Any, level: int) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return _render_markdown_from_mapping(value, level=level)
    if isinstance(value, list):
        return _render_markdown_from_list(value)
    if value is None:
        return ""
    return str(value)
