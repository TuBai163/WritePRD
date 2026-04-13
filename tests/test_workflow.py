from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import make_root, make_test_root
from writeprd.llm import LLMTruncatedError
from writeprd.models import (
    ConfirmationContext,
    ConfirmationMode,
    ResearchCitation,
    ResearchFinding,
    SectionNode,
    TaskState,
    WorkflowStage,
    utc_now,
)
from writeprd.normalization import normalize_structured_output
from writeprd.stage_catalog import STAGE_DEFINITIONS
from writeprd.workflow import WorkflowApplication, build_application


RUNNER = CliRunner()


def stage_output(title: str, summary: str, content: str, open_questions: list[dict] | None = None) -> dict:
    return {
        "title": title,
        "summary": summary,
        "content": content,
        "assumptions": [],
        "risks": [],
        "open_questions": open_questions or [],
    }


def overview_output(title: str, summary: str, open_questions: list[dict] | None = None) -> dict:
    return {
        "title": title,
        "summary": summary,
        "assumptions": [],
        "risks": [],
        "open_questions": open_questions or [],
    }


def review_output(result: str, summary: str = "ok", open_questions: list[dict] | None = None) -> dict:
    return {
        "result": result,
        "summary": summary,
        "issues": [] if result == "PASS" else ["needs work"],
        "evidence": ["evidence"],
        "recommendations": [] if result == "PASS" else ["fix it"],
        "open_questions": open_questions or [],
    }


def section_node(
    heading: str,
    goal: str,
    estimated_tokens: int = 1200,
    needs_expand: bool = False,
    must_cover: list[str] | None = None,
    children: list[dict] | None = None,
) -> dict:
    return {
        "heading": heading,
        "goal": goal,
        "must_cover": must_cover or [heading],
        "estimated_tokens": estimated_tokens,
        "needs_expand": needs_expand,
        "children": children or [],
    }


def template_decision(action: str, section_heading: str, reason: str, based_on_template_heading: str = "") -> dict:
    return {
        "action": action,
        "section_heading": section_heading,
        "reason": reason,
        "based_on_template_heading": based_on_template_heading,
    }


def root_framework_output(sections: list[dict], template_decisions: list[dict]) -> dict:
    return {"sections": sections, "template_decisions": template_decisions}


def content_complete(content: str) -> dict:
    return {"mode": "complete", "content": content}


def content_need_expand() -> dict:
    return {"mode": "need_expand", "content": ""}


def child_framework(children: list[dict]) -> dict:
    return {"children": children}


def research_finding(stage: WorkflowStage, source: str, query: str = "VAD 怎么选？") -> ResearchFinding:
    return ResearchFinding(
        stage=stage.value,
        source=source,
        query=query,
        question=query,
        recommendation="优先考虑 WebRTC VAD 作为 MVP 默认方案",
        alternatives=["Silero VAD", "硬件 VAD"],
        reasoning_summary="WebRTC VAD 在实时性和工程成熟度上更平衡。",
        citations=[
            ResearchCitation(
                title="WebRTC VAD",
                url="https://github.com/wiseman/py-webrtcvad",
                snippet="A simple VAD wrapper",
                source_tier="TIER_1",
            )
        ],
        source_tier="TIER_1",
    )


def build_test_app(base: Path, monkeypatch: pytest.MonkeyPatch, outputs: list[dict | Exception]) -> WorkflowApplication:
    root = make_root(base)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("FEISHU_APP_SECRET", "test-secret")
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", "verify-token")
    workflow = build_application(root)
    queue = list(outputs)
    workflow.test_feishu_events = []

    def fake_generate_structured(system_prompt: str, schema, trace_dir=None, max_tokens=None):
        while queue and schema.__name__ != "RootFrameworkOutput":
            peek = queue[0]
            if isinstance(peek, dict) and set(peek.keys()) == {"sections", "template_decisions"}:
                queue.pop(0)
                continue
            break
        assert queue, f"LLM output queue exhausted for schema {schema.__name__}"
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        normalized, _ = normalize_structured_output(schema, item)
        return schema.model_validate(normalized)

    def fake_send_confirmation(
        state: TaskState,
        summary: str,
        risks: list[str],
        review_issues: list[str],
        pending_questions: list[str],
    ) -> ConfirmationContext:
        workflow.test_feishu_events.append(
            (
                "confirmation",
                state.task_id,
                {
                    "status": state.status.value,
                    "summary": summary,
                    "risks": risks,
                    "review_issues": review_issues,
                    "pending_questions": pending_questions,
                },
            )
        )
        return ConfirmationContext(
            stage=state.current_stage.value if state.current_stage else "unknown",
            message_id=f"msg-{state.task_id}-{state.status.value}",
            mode=ConfirmationMode.MANUAL_FALLBACK,
            sent_at=utc_now(),
        )

    def fake_send_question_notification(state: TaskState, questions: list[dict] | list) -> ConfirmationContext:
        workflow.test_feishu_events.append(("question", state.task_id, len(questions)))
        return ConfirmationContext(
            stage=state.current_stage.value if state.current_stage else "unknown",
            message_id=f"question-{state.task_id}-{state.status.value}",
            mode=ConfirmationMode.PUBLIC_WEBHOOK,
            sent_at=utc_now(),
        )

    def fake_send_status_update(state: TaskState, text: str) -> str:
        workflow.test_feishu_events.append(("status", state.task_id, text))
        return f"status-{state.task_id}"

    workflow.services.llm.generate_structured = fake_generate_structured
    workflow.services.feishu.send_confirmation = fake_send_confirmation
    workflow.services.feishu.send_question_notification = fake_send_question_notification
    workflow.services.feishu.send_status_update = fake_send_status_update
    return workflow


def suggested_sections(stage: WorkflowStage) -> list[dict]:
    return [
        section_node(
            heading=spec.heading,
            goal=spec.goal,
            must_cover=list(spec.must_cover),
        )
        for spec in STAGE_DEFINITIONS[stage].suggested_root_sections
    ]


def keep_all_template_decisions(stage: WorkflowStage) -> list[dict]:
    return [
        template_decision("keep", spec.heading, "template applies to this stage", based_on_template_heading=spec.heading)
        for spec in STAGE_DEFINITIONS[stage].suggested_root_sections
    ]


def recursive_stage_outputs(stage: WorkflowStage, title: str, summary: str) -> list[dict]:
    sections = suggested_sections(stage)
    outputs: list[dict] = [
        overview_output(title, summary),
        root_framework_output(sections, keep_all_template_decisions(stage)),
    ]
    outputs.extend(
        content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
        for item in sections
    )
    outputs.extend([review_output("PASS"), review_output("PASS")])
    return outputs


def full_prd_generation_outputs() -> list[dict]:
    return [
        stage_output("req", "req summary", "req content"),
        *recursive_stage_outputs(WorkflowStage.SOLUTION_DESIGN, "solution", "solution summary"),
        *recursive_stage_outputs(WorkflowStage.ROADMAP_DESIGN, "roadmap", "roadmap summary"),
        *recursive_stage_outputs(WorkflowStage.MODULE_SPLIT, "modules", "module split summary"),
        *recursive_stage_outputs(WorkflowStage.MODULE_FUNCTION, "functions", "module function summary"),
        *recursive_stage_outputs(WorkflowStage.FINAL_PRD, "final prd", "final prd summary"),
    ]


def complete_workflow(workflow: WorkflowApplication, state: TaskState) -> TaskState:
    while state.status.value != "COMPLETED":
        state = workflow.reply(state.task_id, "confirm")
        if state.status.value != "COMPLETED":
            state = workflow.resume(state.task_id)
    return state


def test_run_stops_at_first_confirmation_with_recursive_solution(monkeypatch: pytest.MonkeyPatch) -> None:
    workflow = build_test_app(
        make_test_root("wait_recursive"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            *recursive_stage_outputs(WorkflowStage.SOLUTION_DESIGN, "solution", "solution summary"),
        ],
    )
    state = workflow.run("build a PRD agent")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"
    solution_artifact = (
        workflow.services.artifacts.task_dir(state.task_id)
        / STAGE_DEFINITIONS[WorkflowStage.SOLUTION_DESIGN].artifact_filename
    )
    assert solution_artifact.exists()


def test_solution_stage_dedupes_repeated_blocking_question_after_feedback(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections = suggested_sections(stage)
    repeated_review_question = {
        "question": "MVP阶段是否必须支持离线运行？",
        "impact": "影响设备能力边界和成本",
        "blocking": True,
    }
    repeated_overview_question = {
        "question": "MVP阶段是否必须支持离线运行？",
        "impact": "影响设备能力边界和成本",
        "blocking": True,
    }
    workflow = build_test_app(
        make_test_root("solution_question_dedup"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output("solution", "solution summary"),
            root_framework_output(sections, keep_all_template_decisions(stage)),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections
            ],
            review_output("PASS", open_questions=[repeated_review_question]),
            overview_output("solution", "solution summary", open_questions=[repeated_overview_question]),
            root_framework_output(sections, keep_all_template_decisions(stage)),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections
            ],
            review_output("PASS"),
            review_output("PASS"),
        ],
    )

    state = workflow.run("build a PRD agent")
    assert state.status.value == "BLOCKED_BY_QUESTION"

    state = workflow.reply(state.task_id, "补充：MVP阶段必须支持离线运行")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"

    open_items = [
        item
        for item in state.metadata.get("open_questions", [])
        if item["stage"] == WorkflowStage.SOLUTION_DESIGN.value and item["status"] == "OPEN"
    ]
    assert open_items == []


def test_solution_review_dedupes_repeated_blocking_question_after_feedback(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections = suggested_sections(stage)
    repeated_stage_question = {
        "question": "MVP阶段是否需要支持家长控制？",
        "impact": "影响交互边界和权限模型",
        "blocking": True,
    }
    repeated_review_question = {
        "question": "MVP阶段是否需要支持家长控制？",
        "impact": "影响交互边界和权限模型",
        "blocking": True,
    }
    workflow = build_test_app(
        make_test_root("solution_review_question_dedup"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output("solution", "solution summary", open_questions=[repeated_stage_question]),
            overview_output("solution", "solution summary"),
            root_framework_output(sections, keep_all_template_decisions(stage)),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections
            ],
            review_output("PASS", open_questions=[repeated_review_question]),
            review_output("PASS"),
        ],
    )

    state = workflow.run("build a PRD agent")
    assert state.status.value == "BLOCKED_BY_QUESTION"

    state = workflow.reply(state.task_id, "补充：MVP阶段暂不支持家长控制")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"

    open_items = [
        item
        for item in state.metadata.get("open_questions", [])
        if item["stage"] == WorkflowStage.SOLUTION_DESIGN.value and item["status"] == "OPEN"
    ]
    assert open_items == []


def test_blocked_question_reply_splits_numbered_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    workflow = build_test_app(
        make_test_root("numbered_reply_split"),
        monkeypatch,
        [
            stage_output(
                "req",
                "req summary",
                "req content",
                open_questions=[
                    {
                        "question": "是否需要唤醒词？",
                        "impact": "影响语音交互策略",
                        "blocking": True,
                    },
                    {
                        "question": "通信方式使用什么？",
                        "impact": "影响硬件方案",
                        "blocking": True,
                    },
                ],
            ),
        ],
    )

    state = workflow.run("build a PRD agent")
    assert state.status.value == "BLOCKED_BY_QUESTION"

    workflow.services.config.app.reply_auto_resume = False
    state = workflow.reply(state.task_id, "补充：1. 不需要唤醒词\n2. 通信使用 Wi-Fi")
    assert state.status.value == "UNDERSTANDING_REQUIREMENT"
    answered = [item for item in state.metadata["open_questions"] if item["status"] == "ANSWERED"]
    assert [item["resolved_by_feedback"] for item in answered] == ["不需要唤醒词", "通信使用 Wi-Fi"]
    assert [item["text"] for item in state.metadata["feedback_history"][-2:]] == ["不需要唤醒词", "通信使用 Wi-Fi"]


def test_overview_questions_trigger_research_before_blocking(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections = suggested_sections(stage)
    workflow = build_test_app(
        make_test_root("research_on_overview_question"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output(
                "solution",
                "solution summary",
                open_questions=[
                    {
                        "question": "VAD 怎么选？",
                        "impact": "影响语音链路的实时性和部署复杂度",
                        "blocking": True,
                    }
                ],
            ),
            overview_output("solution", "solution summary with research"),
            root_framework_output(sections, keep_all_template_decisions(stage)),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections
            ],
            review_output("PASS"),
            review_output("PASS"),
        ],
    )
    workflow.services.config.app.research_enabled = True
    research_calls: list[tuple[str, str, list[str]]] = []

    def fake_research(state, stage_arg, source, questions, task_dir=None):
        research_calls.append((stage_arg.value, source, [item.question for item in questions]))
        return [research_finding(stage_arg, source)]

    workflow.services.research.research = fake_research

    state = workflow.run("build a PRD agent")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"
    assert research_calls == [("solution_design", "overview", ["VAD 怎么选？"])]
    assert not any(event[0] == "question" for event in workflow.test_feishu_events)
    assert state.metadata["research_findings"][0]["recommendation"] == "优先考虑 WebRTC VAD 作为 MVP 默认方案"
    research_artifact = workflow.services.artifacts.task_dir(state.task_id) / "research_findings.md"
    assert research_artifact.exists()
    assert "WebRTC VAD" in research_artifact.read_text(encoding="utf-8")


def test_empty_research_does_not_ask_user_for_technical_question(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections = suggested_sections(stage)
    workflow = build_test_app(
        make_test_root("empty_research_not_user_block"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output(
                "solution",
                "solution summary",
                open_questions=[
                    {
                        "question": "VAD 怎么选？",
                        "impact": "影响语音链路的实时性和部署复杂度",
                        "blocking": True,
                    }
                ],
            ),
            root_framework_output(sections, keep_all_template_decisions(stage)),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections
            ],
            review_output("PASS"),
            review_output("PASS"),
        ],
    )
    workflow.services.config.app.research_enabled = True
    workflow.services.research.research = lambda state, stage, source, questions, task_dir=None: []

    state = workflow.run("build a PRD agent")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"
    assert not any(event[0] == "question" for event in workflow.test_feishu_events)
    open_items = [item for item in state.metadata.get("open_questions", []) if item["status"] == "OPEN"]
    assert open_items == []
    assert state.metadata["research_skipped_reasons"][-1]["reason"] == "no usable research findings"


def test_review_questions_trigger_research_and_rerun_review(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections = suggested_sections(stage)
    workflow = build_test_app(
        make_test_root("research_on_review_question"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output("solution", "solution summary"),
            root_framework_output(sections, keep_all_template_decisions(stage)),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections
            ],
            review_output(
                "PASS_WITH_RISK",
                summary="need more grounding",
                open_questions=[
                    {
                        "question": "VAD 怎么选？",
                        "impact": "需要比较方案并给出推荐",
                        "blocking": False,
                    }
                ],
            ),
            review_output("PASS_WITH_RISK", summary="grounded after research"),
            review_output("PASS"),
        ],
    )
    workflow.services.config.app.research_enabled = True
    research_calls: list[tuple[str, str]] = []

    def fake_research(state, stage_arg, source, questions, task_dir=None):
        research_calls.append((stage_arg.value, source))
        return [research_finding(stage_arg, source)]

    workflow.services.research.research = fake_research

    state = workflow.run("build a PRD agent")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"
    assert research_calls == [("solution_design", "review_tradeoff")]
    assert not any(event[0] == "question" for event in workflow.test_feishu_events)
    assert state.metadata["decision_reviews"][-1]["summary"] == "grounded after research"


def test_internal_review_questions_do_not_reach_user_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections = suggested_sections(stage)
    workflow = build_test_app(
        make_test_root("internal_review_questions_filtered"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output("solution", "solution summary"),
            root_framework_output(sections, keep_all_template_decisions(stage)),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections
            ],
            review_output(
                "PASS_WITH_RISK",
                summary="needs refinement",
                open_questions=[
                    {
                        "question": "在Agent架构中，`orchestrator`层的`scheduler.py`、`round_manager.py`和`context_builder.py`的具体交互逻辑和数据流转细节是什么？",
                        "impact": "Need clarification before continuing",
                        "blocking": False,
                    }
                ],
            ),
            review_output("PASS"),
        ],
    )

    state = workflow.run("build a PRD agent")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"
    assert not any(event[0] == "question" for event in workflow.test_feishu_events)
    assert [
        item for item in state.metadata.get("open_questions", []) if item.get("status") == "OPEN"
    ] == []
    confirmation_event = next(event for event in workflow.test_feishu_events if event[0] == "confirmation")
    assert confirmation_event[2]["pending_questions"] == []
    assert confirmation_event[2]["review_issues"] == ["needs work"]


def test_solution_stage_user_decision_question_still_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    workflow = build_test_app(
        make_test_root("user_decision_question_blocks"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output(
                "solution",
                "solution summary",
                open_questions=[
                    {
                        "question": "MVP阶段是否必须支持离线运行？",
                        "impact": "影响设备能力边界和成本",
                        "blocking": True,
                    }
                ],
            ),
        ],
    )

    state = workflow.run("build a PRD agent")
    assert state.status.value == "BLOCKED_BY_QUESTION"
    open_items = [item for item in state.metadata.get("open_questions", []) if item["status"] == "OPEN"]
    assert [item["question"] for item in open_items] == ["MVP阶段是否必须支持离线运行？"]
    assert any(event[0] == "question" for event in workflow.test_feishu_events)


def test_recursive_stage_calls_root_framework(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections = suggested_sections(stage)
    workflow = build_test_app(
        make_test_root("root_framework"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output("solution", "solution summary"),
            root_framework_output(sections, keep_all_template_decisions(stage)),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections
            ],
            review_output("PASS"),
            review_output("PASS"),
        ],
    )
    state = workflow.run("build a PRD agent")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"
    trace_path = workflow.services.artifacts.task_dir(state.task_id) / "llm_traces" / "solution_design_root_framework"
    assert trace_path.exists()
    requirements = state.metadata["stage_section_requirements"][WorkflowStage.SOLUTION_DESIGN.value]
    assert [item["heading"] for item in requirements] == [item["heading"] for item in sections]


def test_content_need_expand_then_framework_then_complete(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections = suggested_sections(stage)
    architecture = sections[1]
    architecture["estimated_tokens"] = 5000
    architecture["must_cover"] = ["Service Layer", "Data Layer"]

    workflow = build_test_app(
        make_test_root("expand_then_complete"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output("solution", "solution summary"),
            root_framework_output(sections, keep_all_template_decisions(stage)),
            content_complete(f"{sections[0]['heading']} content covering {', '.join(sections[0]['must_cover'])}"),
            content_need_expand(),
            child_framework(
                [
                    section_node("Service Layer", "Describe the service layer", must_cover=["Service Layer"]),
                    section_node("Data Layer", "Describe the data layer", must_cover=["Data Layer"]),
                ]
            ),
            content_complete("Service Layer content covering Service Layer"),
            content_complete("Data Layer content covering Data Layer"),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections[2:]
            ],
            review_output("PASS"),
            review_output("PASS"),
        ],
    )
    state = workflow.run("build a PRD agent")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"
    artifact = (
        workflow.services.artifacts.task_dir(state.task_id)
        / STAGE_DEFINITIONS[WorkflowStage.SOLUTION_DESIGN].artifact_filename
    ).read_text(encoding="utf-8")
    assert sections[1]["heading"] in artifact
    assert "Service Layer" in artifact
    assert "Data Layer" in artifact


def test_non_root_framework_sections_fallback_does_not_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections = suggested_sections(stage)
    architecture = sections[1]
    architecture["estimated_tokens"] = 5000
    architecture["must_cover"] = ["Service Layer", "Data Layer"]

    workflow = build_test_app(
        make_test_root("non_root_framework_sections_fallback"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output("solution", "solution summary"),
            root_framework_output(sections, keep_all_template_decisions(stage)),
            content_complete(f"{sections[0]['heading']} content covering {', '.join(sections[0]['must_cover'])}"),
            content_need_expand(),
            {
                "sections": [
                    section_node("Service Layer", "Describe the service layer", must_cover=["Service Layer"]),
                    section_node("Data Layer", "Describe the data layer", must_cover=["Data Layer"]),
                ]
            },
            content_complete("Service Layer content covering Service Layer"),
            content_complete("Data Layer content covering Data Layer"),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections[2:]
            ],
            review_output("PASS"),
            review_output("PASS"),
        ],
    )
    state = workflow.run("build a PRD agent")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"
    artifact = (
        workflow.services.artifacts.task_dir(state.task_id)
        / STAGE_DEFINITIONS[WorkflowStage.SOLUTION_DESIGN].artifact_filename
    ).read_text(encoding="utf-8")
    assert "Service Layer" in artifact
    assert "Data Layer" in artifact


def test_framework_duplicate_sections_retry_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections = suggested_sections(stage)
    architecture = sections[1]
    architecture["estimated_tokens"] = 5000
    architecture["must_cover"] = ["user authentication", "access control"]

    workflow = build_test_app(
        make_test_root("framework_duplicate_retry"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output("solution", "solution summary"),
            root_framework_output(sections, keep_all_template_decisions(stage)),
            content_complete(f"{sections[0]['heading']} content covering {', '.join(sections[0]['must_cover'])}"),
            content_need_expand(),
            child_framework(
                [
                    section_node(
                        "User Authentication Flow",
                        "Describe the user login and auth flow",
                        must_cover=["login validation", "token verification"],
                    ),
                    section_node(
                        "User Authentication Mechanism",
                        "Describe the user login and auth mechanism",
                        must_cover=["login validation", "token verification"],
                    ),
                ]
            ),
            child_framework(
                [
                    section_node(
                        "Software Stack",
                        "Describe the software architecture",
                        must_cover=["agent scheduler", "memory management"],
                    ),
                    section_node(
                        "Hardware Stack",
                        "Describe the hardware architecture",
                        must_cover=["MCU", "audio IO"],
                    ),
                ]
            ),
            content_complete("Software Stack content covering agent scheduler, memory management"),
            content_complete("Hardware Stack content covering MCU, audio IO"),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections[2:]
            ],
            review_output("PASS"),
            review_output("PASS"),
        ],
    )
    state = workflow.run("build a PRD agent")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"
    retry_candidates = list(
        (
            workflow.services.artifacts.task_dir(state.task_id) / "llm_traces"
        ).glob("solution_design_framework_2_*_attempt_0/validation.json")
    )
    assert retry_candidates
    retry_payload = json.loads(retry_candidates[0].read_text(encoding="utf-8"))
    assert retry_payload["rule"] == "sibling_duplicate"
    assert retry_payload["status"] == "retry"
    assert "section_framework_retry" in workflow.logs(state.task_id)


def test_framework_normalization_ignores_unexpected_grandchildren(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections = suggested_sections(stage)
    architecture = sections[1]
    architecture["estimated_tokens"] = 5000
    architecture["must_cover"] = ["Service Layer", "Data Layer"]

    workflow = build_test_app(
        make_test_root("framework_drops_grandchildren"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output("solution", "solution summary"),
            root_framework_output(sections, keep_all_template_decisions(stage)),
            content_complete(f"{sections[0]['heading']} content covering {', '.join(sections[0]['must_cover'])}"),
            content_need_expand(),
            child_framework(
                [
                    section_node(
                        "Service Layer",
                        "Describe service layer",
                        must_cover=["Service Layer"],
                        children=[section_node("grandchild should be dropped", "ignored")],
                    ),
                    section_node("Data Layer", "Describe data layer", must_cover=["Data Layer"]),
                ]
            ),
            content_complete("Service Layer content covering Service Layer"),
            content_complete("Data Layer content covering Data Layer"),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections[2:]
            ],
            review_output("PASS"),
            review_output("PASS"),
        ],
    )
    state = workflow.run("build a PRD agent")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"


def _semantic_warning_sections(stage: WorkflowStage) -> tuple[list[dict], list[dict], int]:
    sections = suggested_sections(stage)
    target_index = 3
    original_heading = sections[target_index]["heading"]
    sections[target_index]["heading"] = "Core Data Path"
    sections[target_index]["goal"] = "Describe the complete chain from audio input to TTS output"
    sections[target_index]["must_cover"] = [
        "audio input to speech recognition",
        "speech recognition to intent understanding",
        "intent understanding to LLM decision",
        "LLM response generation to TTS synthesis",
    ]
    sections[target_index]["estimated_tokens"] = 5000
    decisions = keep_all_template_decisions(stage)
    decisions[target_index]["section_heading"] = sections[target_index]["heading"]
    decisions[target_index]["based_on_template_heading"] = original_heading
    return sections, decisions, target_index


def _semantic_warning_child_framework() -> dict:
    return child_framework(
        [
            section_node("Audio Intake", "Describe raw audio intake", must_cover=["audio capture", "VAD"]),
            section_node("Speech Recognition", "Describe the ASR module", must_cover=["ASR model", "text output"]),
            section_node("Intent and Emotion Analysis", "Describe NLU processing", must_cover=["intent detection", "emotion analysis"]),
            section_node("LLM Decision and Response", "Describe LLM decision and generation", must_cover=["context management", "response generation"]),
            section_node("Text To Speech", "Describe TTS synthesis", must_cover=["TTS model", "audio output"]),
        ]
    )


def _semantic_warning_child_contents() -> list[dict]:
    return [
        content_complete("Audio Intake content covering audio capture, VAD"),
        content_complete("Speech Recognition content covering ASR model, text output"),
        content_complete("Intent and Emotion Analysis content covering intent detection, emotion analysis"),
        content_complete("LLM Decision and Response content covering context management, response generation"),
        content_complete("Text To Speech content covering TTS model, audio output"),
    ]


def test_framework_semantic_warning_does_not_fail_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections, decisions, target_index = _semantic_warning_sections(stage)

    workflow = build_test_app(
        make_test_root("framework_warning_allows_progress"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output("solution", "solution summary"),
            root_framework_output(sections, decisions),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections[:target_index]
            ],
            content_need_expand(),
            _semantic_warning_child_framework(),
            *_semantic_warning_child_contents(),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections[target_index + 1 :]
            ],
            review_output("PASS"),
            review_output("PASS"),
        ],
    )
    state = workflow.run("build a PRD agent")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"


def test_expand_section_node_recursion_limit_falls_back_to_leaf(monkeypatch: pytest.MonkeyPatch) -> None:
    from writeprd.workflow import RetryableWorkflowError

    workflow = build_test_app(make_test_root("recursion_limit_leaf_fallback"), monkeypatch, [])
    task_dir = workflow.services.artifacts.task_dir("task_recursion_limit")
    task_dir.mkdir(parents=True, exist_ok=True)
    definition = STAGE_DEFINITIONS[WorkflowStage.MODULE_FUNCTION]
    node = SectionNode(
        heading="Deep Error Handling Node",
        goal="Describe the deepest error handling branch.",
        must_cover=["error codes", "fallback behavior"],
        children=[
            SectionNode(
                heading="Too Deep Child",
                goal="This child should be pruned by fallback.",
                must_cover=["too deep"],
            )
        ],
    )

    def fake_validate_section_nodes(sections, stage, depth, parent_heading):
        raise RetryableWorkflowError("section expansion exceeded recursion limit")

    monkeypatch.setattr(workflow, "_validate_section_nodes", fake_validate_section_nodes)

    rendered = workflow._expand_section_node(
        state=TaskState(task_id="task_recursion_limit", title="demo"),
        definition=definition,
        overview_summary="module function summary",
        node=node,
        depth=4,
        path_indices=[1, 1, 1, 1],
        parent_chain=[],
        task_dir=task_dir,
        prompt_versions={},
        expanded_paths=set(),
    )

    assert "Deep Error Handling Node" in rendered
    assert "Too Deep Child" not in rendered


def test_framework_semantic_warning_quality_fail_returns_to_current_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections, decisions, target_index = _semantic_warning_sections(stage)

    workflow = build_test_app(
        make_test_root("framework_warning_quality_fail"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output("solution", "solution summary"),
            root_framework_output(sections, decisions),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections[:target_index]
            ],
            content_need_expand(),
            _semantic_warning_child_framework(),
            *_semantic_warning_child_contents(),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections[target_index + 1 :]
            ],
            review_output("PASS"),
            review_output("FAIL"),
        ],
    )
    workflow.services.config.app.max_auto_iterations = 3
    state = workflow.run("build a PRD agent")
    assert state.status.value == "DESIGNING_SOLUTION"
    assert state.last_event.value == "QUALITY_CHECK_FAILED"


def test_framework_semantic_warning_pass_with_risk_allows_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections, decisions, target_index = _semantic_warning_sections(stage)

    workflow = build_test_app(
        make_test_root("framework_warning_pass_with_risk"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output("solution", "solution summary"),
            root_framework_output(sections, decisions),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections[:target_index]
            ],
            content_need_expand(),
            _semantic_warning_child_framework(),
            *_semantic_warning_child_contents(),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections[target_index + 1 :]
            ],
            review_output("PASS"),
            review_output("PASS_WITH_RISK"),
        ],
    )
    state = workflow.run("build a PRD agent")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"


def test_content_truncation_falls_back_to_framework(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections = suggested_sections(stage)
    architecture = sections[1]
    architecture["estimated_tokens"] = 5000
    architecture["must_cover"] = ["Service Layer", "Data Layer"]
    workflow = build_test_app(
        make_test_root("truncated_to_framework"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output("solution", "solution summary"),
            root_framework_output(sections, keep_all_template_decisions(stage)),
            content_complete(f"{sections[0]['heading']} content covering {', '.join(sections[0]['must_cover'])}"),
            LLMTruncatedError("response truncated by max_tokens"),
            child_framework(
                [
                    section_node("Service Layer", "Describe Service Layer", must_cover=["Service Layer"]),
                    section_node("Data Layer", "Describe Data Layer", must_cover=["Data Layer"]),
                ]
            ),
            content_complete("Service Layer content covering Service Layer"),
            content_complete("Data Layer content covering Data Layer"),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections[2:]
            ],
            review_output("PASS"),
            review_output("PASS"),
        ],
    )
    state = workflow.run("build a PRD agent")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"


def test_recursive_depth_limit_falls_back_to_compact_leaf(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections = suggested_sections(stage)
    architecture = sections[1]
    architecture["estimated_tokens"] = 5000
    architecture["must_cover"] = ["Level 2"]
    workflow = build_test_app(
        make_test_root("depth_limit"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            overview_output("solution", "solution summary"),
            root_framework_output(sections, keep_all_template_decisions(stage)),
            content_complete(f"{sections[0]['heading']} content covering {', '.join(sections[0]['must_cover'])}"),
            content_need_expand(),
            child_framework([section_node("Level 2", "Describe level 2", estimated_tokens=5000, must_cover=["Level 3"])]),
            content_need_expand(),
            child_framework([section_node("Level 3", "Describe level 3", estimated_tokens=5000, must_cover=["Level 4"])]),
            content_need_expand(),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections[2:]
            ],
            review_output("PASS"),
            review_output("PASS"),
        ],
    )
    state = workflow.run("build a PRD agent")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"
    artifact = (
        workflow.services.artifacts.task_dir(state.task_id)
        / STAGE_DEFINITIONS[WorkflowStage.SOLUTION_DESIGN].artifact_filename
    ).read_text(encoding="utf-8")
    assert "Level 3" in artifact
    assert "Level 4" in artifact


def test_module_split_child_framework_overflow_is_compacted(monkeypatch: pytest.MonkeyPatch) -> None:
    stage = WorkflowStage.MODULE_SPLIT
    sections = suggested_sections(stage)
    overflow_children = [
        section_node("API Gateway", "Describe API Gateway", must_cover=["routing"]),
        section_node("User Service", "Describe user service", must_cover=["auth"]),
        section_node("ASR Service", "Describe ASR service", must_cover=["speech to text"]),
        section_node("NLU Service", "Describe NLU service", must_cover=["intent parsing"]),
        section_node("Emotion Service", "Describe emotion service", must_cover=["emotion analysis"]),
        section_node("Memory Service", "Describe memory service", must_cover=["long term memory"]),
        section_node("LLM Service", "Describe LLM service", must_cover=["response generation"]),
        section_node("TTS Service", "Describe TTS service", must_cover=["speech synthesis"]),
        section_node("Analytics Service", "Describe analytics service", must_cover=["telemetry"]),
    ]

    workflow = build_test_app(
        make_test_root("module_split_child_overflow"),
        monkeypatch,
        [
            stage_output("req", "req summary", "req content"),
            *recursive_stage_outputs(WorkflowStage.SOLUTION_DESIGN, "solution", "solution summary"),
            *recursive_stage_outputs(WorkflowStage.ROADMAP_DESIGN, "roadmap", "roadmap summary"),
            overview_output("modules", "module split summary"),
            root_framework_output(sections, keep_all_template_decisions(stage)),
            content_complete(f"{sections[0]['heading']} content covering {', '.join(sections[0]['must_cover'])}"),
            content_need_expand(),
            child_framework(
                [
                    section_node(
                        "Cloud Service Modules",
                        "Describe cloud service modules",
                        estimated_tokens=5000,
                        must_cover=[item["heading"] for item in overflow_children],
                    )
                ]
            ),
            content_need_expand(),
            child_framework(overflow_children),
            content_complete("API Gateway content covering routing"),
            content_complete("User Service content covering auth"),
            content_complete("ASR Service content covering speech to text"),
            content_complete("NLU Service content covering intent parsing"),
            content_complete("Emotion Service content covering emotion analysis"),
            content_complete("Memory Service content covering long term memory"),
            content_complete("LLM Service content covering response generation"),
            content_complete("Remaining Supporting Modules content covering TTS and analytics"),
            *[
                content_complete(f"{item['heading']} content covering {', '.join(item['must_cover'])}")
                for item in sections[2:]
            ],
            review_output("PASS"),
            review_output("PASS"),
        ],
    )

    state = workflow.run("build a PRD agent")
    state = workflow.reply(state.task_id, "confirm")
    state = workflow.reply(state.task_id, "confirm")
    assert state.status.value == "WAITING_CONFIRM_MODULES"
    artifact = (
        workflow.services.artifacts.task_dir(state.task_id)
        / STAGE_DEFINITIONS[WorkflowStage.MODULE_SPLIT].artifact_filename
    ).read_text(encoding="utf-8")
    assert "Remaining Supporting Modules" in artifact
