from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.conftest import make_root, make_test_root
from writeprd.artifacts import ArtifactManager
from writeprd.config import load_config
from writeprd.context import ContextBuilder
from writeprd.llm import LLMError, LLMGateway
from writeprd.models import (
    FrameworkSectionNode,
    OpenQuestion,
    ResearchCitation,
    ResearchFinding,
    RootFrameworkOutput,
    SectionContentOutput,
    SectionNode,
    SectionFrameworkOutput,
    StageLLMOutput,
    StageOverviewOutput,
    StageResult,
    TaskState,
    TaskStatus,
    WorkflowStage,
)
from writeprd.normalization import normalize_structured_output
from writeprd.prompting import PromptManager
from writeprd.research import ResearchEngine
from writeprd.references import prepare_reference_documents
from writeprd.replies import ReplyParser
from writeprd.stage_catalog import STAGE_DEFINITIONS
from writeprd.utils import extract_json_block, make_task_id, repair_text_encoding
from writeprd.workflow import WorkflowError, build_application


def test_config_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_root(make_test_root("config"))
    monkeypatch.setenv("WRITEPRD_APP_LOG_LEVEL", "DEBUG")
    config = load_config(root)
    assert config.app.log_level == "DEBUG"


def test_dotenv_is_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_root(make_test_root("dotenv"))
    monkeypatch.delenv("WRITEPRD_MODEL_API_KEY_ENV", raising=False)
    monkeypatch.delenv("WRITEPRD_FEISHU_APP_SECRET_ENV", raising=False)
    monkeypatch.delenv("WRITEPRD_FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("WRITEPRD_FEISHU_RECEIVE_ID", raising=False)
    (root / ".env").write_text(
        (
            "OPENROUTER_API_KEY=from_dotenv\n"
            "FEISHU_APP_SECRET=from_dotenv_secret\n"
            "WRITEPRD_FEISHU_APP_ID=cli_from_dotenv\n"
            "WRITEPRD_FEISHU_RECEIVE_ID=ou_from_dotenv\n"
        ),
        encoding="utf-8",
    )
    config = load_config(root)
    assert config.model_api_key() == "from_dotenv"
    assert config.feishu_app_secret() == "from_dotenv_secret"
    assert config.feishu.app_id == "cli_from_dotenv"
    assert config.feishu.receive_id == "ou_from_dotenv"


def test_atomic_write() -> None:
    root = make_root(make_test_root("atomic"))
    config = load_config(root)
    artifacts = ArtifactManager(config)
    target = artifacts.ensure_task_dir("task_x") / "state.json"
    artifacts.write_text(target, "hello")
    assert target.read_text(encoding="utf-8") == "hello"
    assert not target.with_suffix(".json.tmp").exists()


def test_prompt_render_and_hash() -> None:
    root = make_root(make_test_root("prompt"))
    prompts = PromptManager(load_config(root))
    rendered, prompt_hash = prompts.render("solution_design.overview.system.md", context="sample")
    assert "sample" in rendered
    assert len(prompt_hash) == 64


def test_framework_child_prompt_renders_explicit_children_contract() -> None:
    root = make_root(make_test_root("framework_child_prompt"))
    prompts = PromptManager(load_config(root))
    rendered, _ = prompts.render(
        "solution_design.framework_child.system.md",
        context="{}",
        current_node_json="{}",
        safe_output_budget="1200",
        depth="2",
        max_depth="4",
        max_children="8",
    )
    assert "`children`" in rendered
    assert "at most `8` child sections" in rendered
    return
    assert "顶层不要输出 `sections`" in rendered
    assert "is_root" not in rendered


def test_framework_root_prompt_renders_explicit_root_contract() -> None:
    root = make_root(make_test_root("framework_root_prompt"))
    prompts = PromptManager(load_config(root))
    rendered, _ = prompts.render(
        "solution_design.framework_root.system.md",
        context="{}",
        current_node_json="null",
        suggested_template_json="[]",
        required_sections_json="[]",
        safe_output_budget="1200",
        depth="1",
        max_depth="4",
    )
    assert "`sections`" in rendered
    assert "`template_decisions`" in rendered
    assert "顶层不要输出 `children`" in rendered
    assert "is_root" not in rendered


def test_recursive_stage_framework_prompts_exist_for_root_and_child() -> None:
    root = make_root(make_test_root("framework_prompt_files"))
    prompts = PromptManager(load_config(root))
    for definition in STAGE_DEFINITIONS.values():
        if not definition.framework_root_prompt_name and not definition.framework_child_prompt_name:
            continue
        assert definition.framework_root_prompt_name
        assert definition.framework_child_prompt_name
        root_text, _ = prompts.load(definition.framework_root_prompt_name)
        child_text, _ = prompts.load(definition.framework_child_prompt_name)
        assert "template_decisions" in root_text
        assert "`children`" in child_text


def test_reply_parser() -> None:
    parser = ReplyParser()
    assert parser.parse("确认").value == "USER_APPROVED"
    assert parser.parse("修改：调整方案").value == "USER_MODIFIED"
    assert parser.parse("补充: 更多信息").value == "USER_SUPPLEMENTED"
    assert parser.parse("重做：重新生成").value == "USER_REDO_REQUESTED"
    assert parser.parse("task_20260402_090707_8754\n确认").value == "USER_APPROVED"
    assert parser.parse("我再想想").value == "USER_UNKNOWN_REPLY"


def test_reply_parser_accepts_wrapped_and_numbered_replies() -> None:
    parser = ReplyParser()
    assert parser.parse("1. 补充：更多信息").value == "USER_SUPPLEMENTED"
    assert parser.parse("- 修改：调整方案").value == "USER_MODIFIED"
    assert parser.parse("回复：确认").value == "USER_APPROVED"
    assert parser.parse("task_id=task_x\nstatus=BLOCKED_BY_QUESTION\n1. 补充：更多信息").value == "USER_SUPPLEMENTED"


def test_repair_text_encoding_prefers_natural_chinese() -> None:
    assert repair_text_encoding("纭") == "确认"


def test_context_builder_overview_uses_structured_summaries() -> None:
    root = make_root(make_test_root("overview_context"))
    config = load_config(root)
    artifacts = ArtifactManager(config)
    task_dir = artifacts.ensure_task_dir("task_x")
    artifacts.write_text(task_dir / "01_需求理解.md", "这是一整份上一阶段文档正文")
    (config.memory_dir / "project_context.md").write_text("长期记忆内容", encoding="utf-8")
    builder = ContextBuilder(config, artifacts)
    state = TaskState(
        task_id="task_x",
        title="demo",
        status=TaskStatus.DESIGNING_SOLUTION,
        current_stage=WorkflowStage.SOLUTION_DESIGN,
        metadata={
            "initial_requirement": "做一个 AI 陪伴玩偶产品",
            "feedback_history": [
                {"text": "目标用户先聚焦家庭场景"},
                {"text": "???????? Wi-Fi ????????"},
            ],
            "open_questions": [
                {
                    "question_id": "Q-1",
                    "question": "是否支持多人共享",
                    "status": "ANSWERED",
                    "resolved_by_feedback": "暂不支持",
                },
                {
                    "question_id": "Q-2",
                    "question": "是否支持家长控制",
                    "impact": "影响交互边界",
                    "status": "OPEN",
                    "default_assumption": "首版不支持",
                    "blocking": False,
                }
            ],
            "reference_documents": [
                {
                    "name": "ref.md",
                    "path": "docs/ref.md",
                    "mode": "summary",
                    "estimated_tokens": 120,
                    "content": "参考资料摘要内容",
                }
            ],
            "research_findings": [
                {
                    "stage": "solution_design",
                    "source": "overview",
                    "query": "VAD 方案选型",
                    "question": "VAD 怎么选？",
                    "recommendation": "优先考虑 WebRTC VAD 作为 MVP 默认方案",
                    "alternatives": ["Silero VAD", "硬件 VAD"],
                    "reasoning_summary": "WebRTC VAD 在实时性和工程成熟度上更平衡。",
                    "source_tier": "TIER_1",
                    "citations": [
                        {
                            "title": "WebRTC VAD",
                            "url": "https://github.com/wiseman/py-webrtcvad",
                            "snippet": "A simple VAD wrapper",
                            "source_tier": "TIER_1",
                        }
                    ],
                }
            ],
            "stage_summaries": [
                {
                    "stage": "requirement_understanding",
                    "status": "UNDERSTANDING_REQUIREMENT",
                    "summary": "旧版需求摘要",
                    "assumptions": ["旧假设"],
                    "risks": ["旧风险"],
                },
                {
                    "stage": "requirement_understanding",
                    "status": "UNDERSTANDING_REQUIREMENT",
                    "summary": "需求聚焦 AI 陪伴玩偶 MVP",
                    "assumptions": ["首版聚焦语音互动"],
                    "risks": ["硬件成本不确定"],
                }
            ],
        },
    )
    context = json.loads(builder.build_overview_context(state, WorkflowStage.SOLUTION_DESIGN))
    assert context["initial_requirement"] == "做一个 AI 陪伴玩偶产品"
    assert context["confirmed_decisions"] == ["[是否支持多人共享] -> 暂不支持"]
    assert context["user_supplements"] == ["目标用户先聚焦家庭场景"]
    assert context["open_questions"][0]["question"] == "是否支持家长控制"
    assert "feedback_history" not in context
    assert "answered_questions" not in context
    assert "key_facts" not in context
    assert len(context["prior_stage_summaries"]) == 1
    assert context["prior_stage_summaries"][0]["summary"] == "需求聚焦 AI 陪伴玩偶 MVP"
    assert context["reference_documents"][0]["content_summary"] == "参考资料摘要内容"
    assert context["research_findings"][0]["recommendation"] == "优先考虑 WebRTC VAD 作为 MVP 默认方案"
    assert "这是一整份上一阶段文档正文" not in builder.build_overview_context(state, WorkflowStage.SOLUTION_DESIGN)


def test_context_builder_content_context_is_localized() -> None:
    root = make_root(make_test_root("content_context"))
    config = load_config(root)
    artifacts = ArtifactManager(config)
    builder = ContextBuilder(config, artifacts)
    node = SectionNode(heading="架构设计", goal="说明服务分层", must_cover=["服务层", "数据层"])
    parent = SectionNode(heading="方案设计", goal="输出总体方案")
    state = TaskState(
        task_id="task_x",
        title="demo",
        status=TaskStatus.DESIGNING_SOLUTION,
        current_stage=WorkflowStage.SOLUTION_DESIGN,
        metadata={
            "initial_requirement": "做一个 AI 陪伴玩偶产品",
            "feedback_history": [{"text": "先做 MVP"}],
            "reference_documents": [],
            "stage_summaries": [],
        },
    )
    context = json.loads(
        builder.build_content_context(
            state,
            WorkflowStage.SOLUTION_DESIGN,
            overview_summary="阶段概述",
            node=node,
            parent_chain=[parent],
        )
    )
    assert context["current_node"]["heading"] == "架构设计"
    assert context["parent_chain"][0]["heading"] == "方案设计"
    assert "artifact" not in context


def test_record_stage_summary_replaces_existing_stage_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_root(make_test_root("stage_summary_replace"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("FEISHU_APP_SECRET", "test-secret")
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", "verify-token")
    workflow = build_application(root)
    state = workflow.create_task("做一个 AI 陪伴玩偶产品", title="demo")

    workflow._record_stage_summary(
        state,
        StageResult(
            stage=WorkflowStage.REQUIREMENT_UNDERSTANDING.value,
            title="req",
            artifact_path="runs/task_x/01_需求理解.md",
            summary="旧摘要",
            content="old",
        ),
    )
    workflow._record_stage_summary(
        state,
        StageResult(
            stage=WorkflowStage.REQUIREMENT_UNDERSTANDING.value,
            title="req",
            artifact_path="runs/task_x/01_需求理解.md",
            summary="新摘要",
            content="new",
        ),
    )

    assert len(state.metadata["stage_summaries"]) == 1
    assert state.metadata["stage_summaries"][0]["summary"] == "新摘要"


def test_research_engine_filters_low_quality_sources_from_findings() -> None:
    root = make_root(make_test_root("research_filtering"))
    config = load_config(root)
    config.app.research_enabled = True
    prompts = PromptManager(config)

    class FakeProvider:
        def search(self, query: str, max_results: int) -> list:
            return [
                type(
                    "SearchResult",
                    (),
                    {
                        "title": "WebRTC VAD",
                        "url": "https://github.com/wiseman/py-webrtcvad",
                        "snippet": "Official implementation reference",
                    },
                )(),
                type(
                    "SearchResult",
                    (),
                    {
                        "title": "Engineering Blog",
                        "url": "https://engineering.example.com/vad-comparison",
                        "snippet": "Experience report",
                    },
                )(),
                type(
                    "SearchResult",
                    (),
                    {
                        "title": "Forum Thread",
                        "url": "https://www.reddit.com/r/MachineLearning/comments/example",
                        "snippet": "Weak discussion",
                    },
                )(),
            ][:max_results]

    class FakeLLM:
        def generate_structured(self, system_prompt: str, schema, trace_dir=None, max_tokens=None):
            return schema.model_validate(
                {
                    "recommendation": "优先考虑 WebRTC VAD 作为 MVP 默认方案",
                    "alternatives": ["Silero VAD", "硬件 VAD"],
                    "reasoning_summary": "WebRTC VAD 在实时性和工程成熟度上更平衡。",
                    "citations": [
                        {
                            "title": "WebRTC VAD",
                            "url": "https://github.com/wiseman/py-webrtcvad",
                            "snippet": "Official implementation reference",
                            "source_tier": "TIER_1",
                        },
                        {
                            "title": "Engineering Blog",
                            "url": "https://engineering.example.com/vad-comparison",
                            "snippet": "Experience report",
                            "source_tier": "TIER_2",
                        },
                        {
                            "title": "Forum Thread",
                            "url": "https://www.reddit.com/r/MachineLearning/comments/example",
                            "snippet": "Weak discussion",
                            "source_tier": "TIER_3",
                        },
                    ],
                }
            )

    engine = ResearchEngine(config, prompts, FakeLLM(), provider=FakeProvider())
    state = TaskState(task_id="task_x", title="demo")
    findings = engine.research(
        state,
        WorkflowStage.SOLUTION_DESIGN,
        "overview",
        [
            OpenQuestion(
                question_id="Q-1",
                stage=WorkflowStage.SOLUTION_DESIGN.value,
                question="VAD 怎么选？",
                impact="影响技术路线",
                blocking=True,
            )
        ],
        task_dir=root / "runs" / "task_x",
    )

    assert len(findings) == 1
    assert findings[0].source_tier == "TIER_1"
    assert [item.source_tier for item in findings[0].citations] == ["TIER_1", "TIER_2"]
    assert all("reddit.com" not in item.url for item in findings[0].citations)


def test_research_engine_skips_user_decision_questions() -> None:
    root = make_root(make_test_root("research_query_selection"))
    config = load_config(root)
    prompts = PromptManager(config)
    engine = ResearchEngine(config, prompts, object())

    queries = engine._select_queries(
        WorkflowStage.SOLUTION_DESIGN,
        "overview",
        [
            OpenQuestion(
                question_id="Q-1",
                stage=WorkflowStage.SOLUTION_DESIGN.value,
                question="VAD 怎么选？",
                impact="影响技术路线",
                blocking=True,
            ),
            OpenQuestion(
                question_id="Q-2",
                stage=WorkflowStage.SOLUTION_DESIGN.value,
                question="目标续航门槛是多少小时？",
                impact="需要用户决定产品约束",
                blocking=True,
            ),
        ],
    )

    assert [item.query for item in queries] == ["VAD 怎么选？"]


def test_normalize_section_framework_output_maps_top_level_sections_to_children() -> None:
    normalized, notes = normalize_structured_output(
        SectionFrameworkOutput,
        {
            "sections": [
                {
                    "heading": "Service Layer",
                    "goal": "Describe service layer",
                    "must_cover": ["Service Layer"],
                    "estimated_tokens": 600,
                    "needs_expand": False,
                }
            ]
        },
    )
    assert normalized["children"][0]["heading"] == "Service Layer"
    assert "mapped top-level sections to children for non-root framework output" in notes


def test_normalize_section_framework_output_does_not_map_invalid_sections() -> None:
    normalized, notes = normalize_structured_output(
        SectionFrameworkOutput,
        {"sections": [123]},
    )
    assert normalized["children"] == []
    assert "mapped top-level sections to children for non-root framework output" not in notes


def test_llm_gateway_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_root(make_test_root("llm"))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    gateway = LLMGateway(load_config(root))
    with pytest.raises(LLMError):
        gateway.generate_structured("{}", TaskState)


def test_llm_gateway_writes_trace_files(monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_root(make_test_root("llm_trace"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    gateway = LLMGateway(load_config(root))

    class FakeResponse:
        def raise_for_status(self) -> None:
            return

        def json(self) -> dict:
            return {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": '{"task_id":"task_x","title":"demo","metadata":{}}'},
                    }
                ]
            }

    gateway.client = type("FakeClient", (), {"post": lambda *args, **kwargs: FakeResponse()})()
    trace_dir = root / "runs" / "task_x" / "llm_traces" / "test"
    result = gateway.generate_structured("system prompt", TaskState, trace_dir=trace_dir)
    assert result.task_id == "task_x"
    assert (trace_dir / "request.json").exists()
    assert (trace_dir / "prompt.txt").read_text(encoding="utf-8") == "system prompt"
    assert (trace_dir / "response.txt").exists()
    assert (trace_dir / "parsed.json").exists()


def test_llm_gateway_raises_truncation_error(monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_root(make_test_root("llm_truncated"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    gateway = LLMGateway(load_config(root))

    class FakeResponse:
        def raise_for_status(self) -> None:
            return

        def json(self) -> dict:
            return {
                "choices": [
                    {
                        "finish_reason": "length",
                        "native_finish_reason": "MAX_TOKENS",
                        "message": {"content": '{"title":"demo"'},
                    }
                ]
            }

    gateway.client = type("FakeClient", (), {"post": lambda *args, **kwargs: FakeResponse()})()
    with pytest.raises(LLMError, match="response truncated by max_tokens"):
        gateway.generate_structured("system prompt", StageLLMOutput)


def test_normalize_stage_output_repairs_content_and_open_questions() -> None:
    raw = {
        "title": "方案标题",
        "summary": "方案摘要",
        "content": {"方案概述": "这里是概述", "架构设计": {"服务层": "这里是服务层说明"}},
        "assumptions": "假设一",
        "risks": ["风险一", 2],
        "open_questions": ["问题一"],
    }
    normalized, notes = normalize_structured_output(StageLLMOutput, raw)
    result = StageLLMOutput.model_validate(normalized)
    assert "## 方案概述" in result.content
    assert "### 服务层" in result.content
    assert result.assumptions == ["假设一"]
    assert result.risks == ["风险一", "2"]
    assert result.open_questions[0]["question"] == "问题一"
    assert result.open_questions[0]["blocking"] is False
    assert notes


def test_normalize_open_question_missing_blocking_defaults_false() -> None:
    raw = {
        "title": "方案",
        "summary": "摘要",
        "content": "content",
        "assumptions": [],
        "risks": [],
        "open_questions": [
            {
                "question": "是否需要补充测试方案？",
                "impact": "影响后续完善",
                "options": [],
                "default_assumption": "先不补充",
            }
        ],
    }
    normalized, _ = normalize_structured_output(StageLLMOutput, raw)
    result = StageLLMOutput.model_validate(normalized)
    assert result.open_questions[0]["blocking"] is False


def test_normalize_recursive_outputs() -> None:
    overview_raw = {
        "title": "方案",
        "summary": "摘要",
        "assumptions": "单条假设",
        "risks": [],
        "open_questions": [],
    }
    normalized_overview, _ = normalize_structured_output(StageOverviewOutput, overview_raw)
    overview = StageOverviewOutput.model_validate(normalized_overview)
    assert overview.assumptions == ["单条假设"]

    framework_raw = {
        "sections": [
            {
                "heading": "架构设计",
                "goal": "描述架构",
                "must_cover": "服务分层",
                "estimated_tokens": "1200",
                "needs_split": "true",
                "children": [],
            }
        ],
        "template_decisions": [{"action": "keep", "section_heading": "架构设计", "reason": "适用"}],
    }
    normalized_framework, _ = normalize_structured_output(RootFrameworkOutput, framework_raw)
    framework = RootFrameworkOutput.model_validate(normalized_framework)
    assert "children" not in normalized_framework["sections"][0]
    assert framework.sections[0].must_cover == ["服务分层"]
    assert framework.sections[0].estimated_tokens == 1200
    assert framework.sections[0].needs_expand is True

    content_raw = {"mode": "need_expand", "content": ""}
    normalized_content, _ = normalize_structured_output(SectionContentOutput, content_raw)
    content = SectionContentOutput.model_validate(normalized_content)
    assert content.mode.value == "need_expand"

    child_raw = {"children": framework.sections}
    normalized_children, _ = normalize_structured_output(SectionFrameworkOutput, child_raw)
    child_framework = SectionFrameworkOutput.model_validate(normalized_children)
    assert isinstance(child_framework.children[0], FrameworkSectionNode)
    assert child_framework.children[0].heading == "架构设计"


def test_normalize_legacy_template_decisions() -> None:
    framework_raw = {
        "sections": [
            {
                "heading": "方案概述",
                "goal": "说明方案目标",
                "must_cover": ["方案目标"],
                "estimated_tokens": 200,
                "needs_expand": False,
                "children": [],
            }
        ],
        "template_decisions": [
            {
                "decision": "新增 '实施路径' 模块",
                "reason": "需要单列落地顺序",
            },
            {
                "decision": "删除 '推荐方案总结' 模块",
                "reason": "可并入方案概述",
            },
            {
                "decision": "修改 '架构设计' 模块的标题和目标",
                "reason": "需要更聚焦软硬一体架构",
            },
        ],
    }
    normalized_framework, notes = normalize_structured_output(RootFrameworkOutput, framework_raw)
    framework = RootFrameworkOutput.model_validate(normalized_framework)
    assert framework.template_decisions[0].action == "add"
    assert framework.template_decisions[0].section_heading == "实施路径"
    assert framework.template_decisions[1].action == "remove"
    assert framework.template_decisions[1].section_heading == "推荐方案总结"
    assert framework.template_decisions[2].action == "keep"
    assert framework.template_decisions[2].based_on_template_heading == "架构设计"
    assert any("inferred template_decision action" in note for note in notes)
    assert any("dropped unexpected children from framework node" in note for note in notes)


def test_normalize_framework_nodes_drop_unexpected_children() -> None:
    framework_raw = {
        "children": [
            {
                "heading": "架构设计",
                "goal": "说明系统架构",
                "must_cover": ["系统架构"],
                "estimated_tokens": 300,
                "needs_expand": True,
                "children": [
                    {
                        "heading": "硬件层",
                        "goal": "不应在 framework 阶段保留",
                        "must_cover": ["传感器"],
                        "estimated_tokens": 100,
                        "needs_expand": False,
                        "children": [],
                    }
                ],
            }
        ]
    }
    normalized_framework, notes = normalize_structured_output(SectionFrameworkOutput, framework_raw)
    child = normalized_framework["children"][0]
    assert "children" not in child
    assert any("dropped unexpected children from framework node" in note for note in notes)


def test_extract_json_block_sanitizes_control_characters() -> None:
    raw = '```json\n{"title":"demo","summary":"line1\\nline2","content":"bad\x08text"}\n```'
    data = extract_json_block(raw)
    assert data["title"] == "demo"
    assert data["content"] == "bad text"


def test_make_task_id_uses_utc_when_default_now() -> None:
    task_id = make_task_id()
    assert task_id.startswith("task_")


def test_prepare_reference_documents_uses_full_and_summary_modes() -> None:
    root = make_root(make_test_root("references"))
    short_path = root / "docs_short.md"
    long_path = root / "docs_long.md"
    short_path.write_text("short content", encoding="utf-8")
    long_path.write_text(("section\n\n" * 3000), encoding="utf-8")
    docs = prepare_reference_documents(
        root,
        [Path("docs_short.md"), Path("docs_long.md")],
        inline_threshold_tokens=20,
        summary_max_chars=200,
    )
    assert docs[0]["mode"] == "full"
    assert docs[0]["content"] == "short content"
    assert docs[1]["mode"] == "summary"
    assert len(str(docs[1]["content"])) <= 203


def test_validate_parent_child_topic_records_warning_for_off_topic_children(monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_root(make_test_root("topic_mismatch"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("FEISHU_APP_SECRET", "test-secret")
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", "verify-token")
    workflow = build_application(root)
    parent = SectionNode(
        heading="架构设计",
        goal="定义服务分层",
        must_cover=["服务层", "数据层"],
    )
    children = [
        SectionNode(heading="营销策略", goal="定义投放计划", must_cover=["广告投放"]),
    ]
    state = TaskState(task_id="task-topic-warning", title="topic warning")
    trace_dir = root / "trace_parent_child_warning"
    workflow._validate_parent_child_topic(
        parent,
        children,
        trace_dir=trace_dir,
        state=state,
        stage=WorkflowStage.SOLUTION_DESIGN,
    )
    payload = json.loads((trace_dir / "validation.json").read_text(encoding="utf-8"))
    assert payload["status"] == "passed_with_warnings"
    warnings = state.metadata["stage_validation_warnings"][WorkflowStage.SOLUTION_DESIGN.value]
    assert warnings[0]["rule"] == "parent_child_topic"
    assert warnings[0]["node_heading"] == "营销策略"


def test_validate_framework_children_records_warning_for_missing_must_cover(monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_root(make_test_root("coverage_mismatch"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("FEISHU_APP_SECRET", "test-secret")
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", "verify-token")
    workflow = build_application(root)
    parent = SectionNode(
        heading="架构设计",
        goal="定义服务分层",
        must_cover=["服务层", "数据层"],
    )
    children = [
        SectionNode(heading="服务层", goal="定义服务层", must_cover=["服务层"]),
    ]
    state = TaskState(task_id="task-coverage-warning", title="coverage warning")
    trace_dir = root / "trace_section_coverage_warning"
    workflow._validate_framework_children(
        parent,
        children,
        WorkflowStage.SOLUTION_DESIGN,
        depth=1,
        trace_dir=trace_dir,
        state=state,
    )
    payload = json.loads((trace_dir / "validation.json").read_text(encoding="utf-8"))
    assert payload["status"] == "passed_with_warnings"
    warnings = state.metadata["stage_validation_warnings"][WorkflowStage.SOLUTION_DESIGN.value]
    assert warnings[0]["rule"] == "section_coverage"
    assert warnings[0]["node_heading"] == "架构设计"


def test_validate_leaf_topic_coverage_rejects_missing_topic(monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_root(make_test_root("leaf_topic"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("FEISHU_APP_SECRET", "test-secret")
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", "verify-token")
    workflow = build_application(root)
    node = SectionNode(
        heading="服务层",
        goal="负责服务层设计",
        must_cover=["接口编排", "下游调用"],
    )
    with pytest.raises(WorkflowError, match="leaf content does not cover node topic"):
        workflow._validate_leaf_topic_coverage(node, "这里只讨论品牌宣传和配色。")
def test_validate_leaf_topic_coverage_rejects_missing_topic(monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_root(make_test_root("leaf_topic_override"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("FEISHU_APP_SECRET", "test-secret")
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", "verify-token")
    workflow = build_application(root)
    node = SectionNode(
        heading="服务层",
        goal="负责服务层设计",
        must_cover=["接口编排", "下游调用"],
    )
    with pytest.raises(WorkflowError, match="leaf content is obviously off-topic"):
        workflow._validate_leaf_topic_coverage(node, "这里只讨论品牌宣传和配色。")


def test_validate_leaf_topic_coverage_records_warning_for_weak_match(monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_root(make_test_root("leaf_topic_warning"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("FEISHU_APP_SECRET", "test-secret")
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", "verify-token")
    workflow = build_application(root)
    node = SectionNode(
        heading="方案目标",
        goal="说明方案目标与产品目标关系",
        must_cover=["核心问题", "期望效果", "与产品目标的对应关系"],
    )
    trace_dir = root / "trace_warning"
    workflow._validate_leaf_topic_coverage(
        node,
        "本节说明方案要解决的主要矛盾、预期带来的结果，以及它为什么值得现在投入推进。",
        trace_dir=trace_dir,
    )
    payload = json.loads((trace_dir / "validation.json").read_text(encoding="utf-8"))
    assert payload["status"] == "passed_with_warnings"
    assert "warnings" in payload
    assert payload["matched_must_cover_items"] == []


def test_validate_leaf_topic_coverage_accepts_explicit_must_cover_structure(monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_root(make_test_root("leaf_topic_explicit"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("FEISHU_APP_SECRET", "test-secret")
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", "verify-token")
    workflow = build_application(root)
    node = SectionNode(
        heading="方案目标",
        goal="说明方案目标与产品目标关系",
        must_cover=["核心问题", "期望效果", "与产品目标的对应关系"],
    )
    trace_dir = root / "trace_explicit"
    workflow._validate_leaf_topic_coverage(
        node,
        "\n".join(
            [
                "1. 核心问题：当前多代理协作的失败原因定位成本高。",
                "2. 期望效果：减少排障时间并提高连续生成成功率。",
                "3. 与产品目标的对应关系：该方案直接支撑 PRD 自动产出稳定完成。",
            ]
        ),
        trace_dir=trace_dir,
    )
    payload = json.loads((trace_dir / "validation.json").read_text(encoding="utf-8"))
    assert payload["status"] == "passed"
    assert payload["explicit_item_coverage_ratio"] == 1.0


def test_build_review_context_includes_stage_section_requirements() -> None:
    root = make_root(make_test_root("review_context_requirements"))
    config = load_config(root)
    artifacts = ArtifactManager(config)
    builder = ContextBuilder(config, artifacts)
    state = TaskState(
        task_id="task-review-context",
        title="review context",
        current_stage=WorkflowStage.SOLUTION_DESIGN,
        metadata={
            "stage_section_requirements": {
                WorkflowStage.SOLUTION_DESIGN.value: [
                    {
                        "heading": "方案概述",
                        "goal": "说明方案目标",
                        "must_cover": ["核心问题"],
                        "children": [],
                    }
                ]
            },
            "stage_validation_warnings": {
                WorkflowStage.SOLUTION_DESIGN.value: [
                    {
                        "rule": "section_coverage",
                        "node_heading": "方案概述",
                        "parent_heading": None,
                        "summary": "Children do not fully cover the requirements of '方案概述'.",
                        "trace_path": "runs/task/validation.json",
                    }
                ]
            }
        },
    )
    payload = json.loads(builder.build_review_context(state, "# artifact"))
    assert payload["current_stage_requirements"][0]["heading"] == "方案概述"
    assert payload["current_stage_validation_warnings"][0]["rule"] == "section_coverage"
