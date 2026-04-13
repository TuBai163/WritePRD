from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from tests.conftest import make_root, make_test_root
from tests.test_workflow import (
    RUNNER,
    build_test_app,
    complete_workflow,
    content_complete,
    full_prd_generation_outputs,
    keep_all_template_decisions,
    overview_output,
    root_framework_output,
    section_node,
    stage_output,
    suggested_sections,
)
from writeprd.cli import app as cli_app
from writeprd.models import PRDSessionType, WorkflowStage
from writeprd.references import prepare_reference_documents


def test_non_blocking_overview_questions_continue_to_confirmation(monkeypatch) -> None:
    stage = WorkflowStage.SOLUTION_DESIGN
    sections = suggested_sections(stage)
    workflow = build_test_app(
        make_test_root("non_blocking_questions"),
        monkeypatch,
        [
            stage_output("需求", "需求摘要", "需求正文"),
            overview_output(
                "方案",
                "方案摘要",
                open_questions=[
                    {
                        "question": "硬件尺寸是否需要适配多个玩偶规格？",
                        "impact": "影响结构设计细节",
                        "options": ["单规格", "多规格"],
                        "default_assumption": "先按单规格设计",
                        "blocking": False,
                    }
                ],
            ),
            root_framework_output(sections, keep_all_template_decisions(stage)),
            *[
                content_complete(f"{item['heading']}正文，覆盖{','.join(item['must_cover'])}")
                for item in sections
            ],
            {"result": "PASS", "summary": "ok", "issues": [], "evidence": [], "recommendations": [], "open_questions": []},
            {"result": "PASS", "summary": "ok", "issues": [], "evidence": [], "recommendations": [], "open_questions": []},
        ],
    )
    state = workflow.run("做一个 PRD agent")
    assert state.status.value == "WAITING_CONFIRM_SOLUTION"
    pending = [item for item in state.metadata.get("open_questions", []) if item["status"] == "OPEN"]
    assert len(pending) == 1
    assert pending[0]["blocking"] is False


def test_reference_summary_prefers_semantic_sections_over_changelog() -> None:
    root = make_root(make_test_root("reference_semantic_summary"))
    doc_path = root / "docs_product.md"
    doc_path.write_text(
        "\n".join(
            [
                "# 版本记录",
                "| 版本 | 日期 | 说明 |",
                "| --- | --- | --- |",
                "| V0.1 | 2026-01-01 | 初始化 |",
                "",
                "## 背景与目标",
                "该产品面向玩偶用户，目标是建立长期陪伴关系。",
                "",
                "## 架构设计",
                "系统由设备端、服务端、记忆模块和情感理解模块组成。",
                "",
                "## 风险",
                "硬件成本和延迟是主要风险。",
            ]
        ),
        encoding="utf-8",
    )
    docs = prepare_reference_documents(
        root,
        [Path("docs_product.md")],
        inline_threshold_tokens=10,
        summary_max_chars=240,
    )
    summary = str(docs[0]["content"])
    assert docs[0]["mode"] == "summary"
    assert "背景与目标" in summary
    assert "架构设计" in summary
    assert "版本记录" not in summary


def test_prd_ask_redirects_edit_like_request_without_llm(monkeypatch) -> None:
    workflow = build_test_app(make_test_root("prd_ask_redirect"), monkeypatch, full_prd_generation_outputs())
    document = workflow.services.prds.create_document("测试PRD")
    create_session = workflow.services.prds.create_session(
        document.prd_id,
        PRDSessionType.CREATE,
        user_request="做一个 PRD agent",
    )
    state = workflow.run(
        "做一个 PRD agent",
        title=document.title,
        metadata={
            "prd_context": {
                "prd_id": document.prd_id,
                "session_id": create_session.session_id,
                "session_type": PRDSessionType.CREATE.value,
            }
        },
    )
    state = complete_workflow(workflow, state)
    assert state.status.value == "COMPLETED"

    monkeypatch.setattr("writeprd.cli._application", lambda project_root=None: workflow)
    result = RUNNER.invoke(cli_app, ["prd", "ask", document.prd_id, "--question", "请帮我修改状态管理章节"])
    assert result.exit_code == 0
    assert "这更像修改请求" in result.stdout

    session_files = sorted((workflow.services.prds.root_dir / document.prd_id / "sessions").glob("*.json"))
    sessions = [json.loads(path.read_text(encoding="utf-8")) for path in session_files]
    qa_sessions = [item for item in sessions if item["session_type"] == PRDSessionType.QA.value]
    assert qa_sessions
    assert qa_sessions[-1]["target_revision"] is None
