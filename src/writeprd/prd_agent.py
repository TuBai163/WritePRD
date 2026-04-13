from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from writeprd.models import (
    AgentIntent,
    AgentPlan,
    DraftResult,
    ImpactAnalysisOutput,
    PRDQAOutput,
    PRDSession,
    PRDSessionType,
    TaskState,
)
from writeprd.utils import repair_text_encoding, split_markdown_sections

if TYPE_CHECKING:
    from writeprd.workflow import WorkflowApplication


class PRDAgentManager:
    EDIT_HINT_RE = re.compile(r"(修改|补充|重写|调整|完善|新增|删除|改成|帮我改|请改)", re.IGNORECASE)

    def __init__(self, workflow: WorkflowApplication) -> None:
        self.workflow = workflow

    def create(
        self,
        requirement: str,
        *,
        title: str | None = None,
        reference_documents: list[dict[str, Any]] | None = None,
    ) -> tuple[TaskState, str, PRDSession]:
        document = self.workflow.services.prds.create_document(title or requirement[:40] or "PRD")
        session = self.workflow.services.prds.create_session(
            document.prd_id,
            PRDSessionType.CREATE,
            user_request=requirement,
        )
        plan = AgentPlan(
            intent=AgentIntent.CREATE,
            summary="从需求起草并审阅一版完整 PRD",
            steps=[
                "draft_prd_from_requirement",
                "review_changes",
                "publish_revision",
            ],
            target_prd_id=document.prd_id,
        )
        state = self.draft_prd_from_requirement(
            requirement=requirement,
            title=title or document.title,
            reference_documents=reference_documents or [],
            prd_id=document.prd_id,
            session=session,
            plan=plan,
        )
        return state, document.prd_id, session

    def edit(self, prd_id: str, request: str) -> tuple[TaskState, PRDSession, ImpactAnalysisOutput]:
        document = self.load_current_prd(prd_id)
        current_revision = self.workflow.services.prds.resolve_revision(prd_id)
        impact = self.analyze_edit_impact(prd_id, request)
        session = self.workflow.services.prds.create_session(
            prd_id,
            PRDSessionType.EDIT,
            user_request=request,
            base_revision=current_revision,
            detected_targets=impact.affected_sections,
        )
        plan = AgentPlan(
            intent=AgentIntent.EDIT,
            summary="基于当前 PRD 和历史版本进行局部改写",
            steps=[
                "load_current_prd",
                "load_revision_history",
                "search_sections",
                "rewrite_sections",
                "review_changes",
                "publish_revision",
            ],
            target_prd_id=prd_id,
            target_revision=current_revision,
        )
        state = self.rewrite_sections(
            prd_id=prd_id,
            title=document.title,
            base_revision=current_revision,
            request=request,
            impact=impact,
            session=session,
            plan=plan,
        )
        return state, session, impact

    def ask(self, prd_id: str, question: str, revision: str | None = None) -> tuple[PRDQAOutput, PRDSession]:
        if self._looks_like_edit_request(question):
            resolved = self.workflow.services.prds.resolve_revision(prd_id, revision)
            session = self.workflow.services.prds.create_session(
                prd_id,
                PRDSessionType.QA,
                base_revision=resolved,
                question=question,
            )
            answer = PRDQAOutput(
                answer="这更像修改请求。请使用 `prd edit <prd_id> --input \"...\"` 提交修改，我会基于当前版本继续改写。",
                cited_sections=[],
                confidence="高",
                follow_up_questions=[],
            )
            self.workflow.services.prds.update_session(
                session.session_id,
                prd_id,
                status="COMPLETED",
                answer_summary=answer.answer,
                cited_sections=[],
            )
            return answer, self.workflow.services.prds.get_session(prd_id, session.session_id)
        return self.answer_prd_question(prd_id, question, revision=revision)

    def load_current_prd(self, prd_id: str) -> Any:
        return self.workflow.services.prds.get_document(prd_id)

    def load_revision_history(self, prd_id: str, limit: int = 3) -> list[Any]:
        history = self.workflow.services.prds.read_revision_history(prd_id)
        return history[-limit:]

    def search_sections(self, prd_id: str, query: str) -> list[dict[str, str]]:
        markdown = self.workflow.services.prds.read_prd_markdown(prd_id)
        normalized_query = repair_text_encoding(query)
        sections = self._split_sections(markdown)
        matches: list[dict[str, str]] = []
        for section in sections:
            score = 0
            if section["heading"] and section["heading"] in normalized_query:
                score += 3
            for token in re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9_-]{2,}", normalized_query):
                if token and token in section["content"]:
                    score += 1
            if score > 0:
                matches.append({**section, "score": str(score)})
        matches.sort(key=lambda item: int(item["score"]), reverse=True)
        return matches[:5]

    def draft_prd_from_requirement(
        self,
        *,
        requirement: str,
        title: str,
        reference_documents: list[dict[str, Any]],
        prd_id: str,
        session: PRDSession,
        plan: AgentPlan,
    ) -> TaskState:
        return self.workflow.run(
            requirement,
            title=title,
            reference_documents=reference_documents,
            metadata={
                "prd_context": {
                    "prd_id": prd_id,
                    "session_id": session.session_id,
                    "session_type": PRDSessionType.CREATE.value,
                },
                "agent_plan": plan.model_dump(mode="json"),
            },
        )

    def rewrite_sections(
        self,
        *,
        prd_id: str,
        title: str,
        base_revision: str,
        request: str,
        impact: ImpactAnalysisOutput,
        session: PRDSession,
        plan: AgentPlan,
    ) -> TaskState:
        current_markdown = self.workflow.services.prds.read_prd_markdown(prd_id, base_revision)
        current_summary = self.workflow.services.prds.read_revision_summary(prd_id, base_revision)
        decision_log = self.workflow.services.prds._read_decision_log(prd_id, base_revision)
        relevant_sections = self.search_sections(prd_id, request)
        reference_documents: list[dict[str, Any]] = [
            {
                "name": f"{prd_id}-{base_revision}.md",
                "path": str(self.workflow.services.prds.revision_dir(prd_id, base_revision) / "PRD.md"),
                "mode": "full",
                "estimated_tokens": max(1, len(current_markdown) // 4),
                "content": current_markdown,
            },
            {
                "name": f"{prd_id}-{base_revision}-summary.json",
                "path": str(self.workflow.services.prds.revision_dir(prd_id, base_revision) / "summary.json"),
                "mode": "summary",
                "estimated_tokens": max(1, len(current_summary.summary) // 4),
                "content": json.dumps(current_summary.model_dump(mode="json"), ensure_ascii=False, indent=2, default=str),
            },
            {
                "name": f"{prd_id}-{base_revision}-decision_log.json",
                "path": str(self.workflow.services.prds.revision_dir(prd_id, base_revision) / "decision_log.json"),
                "mode": "summary",
                "estimated_tokens": max(1, len(decision_log.entries) * 80),
                "content": json.dumps(decision_log.model_dump(mode="json"), ensure_ascii=False, indent=2, default=str),
            },
        ]
        if relevant_sections:
            reference_documents.append(
                {
                    "name": f"{prd_id}-{base_revision}-matched_sections.md",
                    "path": str(self.workflow.services.prds.revision_dir(prd_id, base_revision) / "PRD.md"),
                    "mode": "summary",
                    "estimated_tokens": max(1, sum(len(item["content"]) for item in relevant_sections) // 4),
                    "content": "\n\n".join(
                        f"## {item['heading']}\n{item['content']}" for item in relevant_sections
                    ),
                }
            )
        edit_request = self._render_edit_request(prd_id, base_revision, request, impact)
        return self.workflow.run(
            edit_request,
            title=title,
            reference_documents=reference_documents,
            metadata={
                "prd_context": {
                    "prd_id": prd_id,
                    "session_id": session.session_id,
                    "session_type": PRDSessionType.EDIT.value,
                    "base_revision": base_revision,
                },
                "agent_plan": plan.model_dump(mode="json"),
                "impact_analysis": impact.model_dump(mode="json"),
            },
        )

    def review_changes(self, state: TaskState) -> DraftResult:
        task_dir = self.workflow.services.artifacts.task_dir(state.task_id)
        artifact_path = task_dir / "PRD.md"
        content = self.workflow.services.artifacts.read_text(artifact_path) if artifact_path.exists() else ""
        questions = []
        for item in state.metadata.get("open_questions", []):
            if item.get("status") == "OPEN":
                questions.append(item)
        return DraftResult(
            task_id=state.task_id,
            status=state.status.value,
            artifact_path=str(artifact_path) if artifact_path.exists() else "",
            content=content,
            assumptions=(state.metadata.get("stage_summaries", [])[-1].get("assumptions", []) if state.metadata.get("stage_summaries") else []),
            pending_confirmations=questions,
            risks=(state.metadata.get("stage_summaries", [])[-1].get("risks", []) if state.metadata.get("stage_summaries") else []),
        )

    def publish_revision(self, state: TaskState) -> str | None:
        context = state.metadata.get("prd_context", {})
        prd_id = str(context.get("prd_id") or "")
        if not prd_id:
            return None
        document = self.workflow.services.prds.get_document(prd_id)
        return document.current_revision

    def answer_prd_question(self, prd_id: str, question: str, revision: str | None = None) -> tuple[PRDQAOutput, PRDSession]:
        return self.workflow.services.prds.ask_prd(prd_id, question, revision=revision)

    def analyze_edit_impact(self, prd_id: str, request: str) -> ImpactAnalysisOutput:
        matches = self.search_sections(prd_id, request)
        affected_sections = [item["heading"] for item in matches]
        normalized = repair_text_encoding(request)
        requires_structure_change = any(
            token in normalized for token in ("新增章节", "删除章节", "调整结构", "重构目录", "合并章节", "拆分章节")
        )
        plan_steps = ["定位受影响章节", "重写受影响内容", "检查术语和前后依赖"]
        risks: list[str] = []
        if requires_structure_change:
            risks.append("本次修改涉及文档结构变化，可能影响章节顺序与引用关系。")
        if not affected_sections:
            risks.append("未能从现有标题中直接定位受影响章节，可能需要较大范围改写。")
        return ImpactAnalysisOutput(
            change_intent=normalized,
            affected_sections=affected_sections,
            requires_structure_change=requires_structure_change,
            edit_plan=plan_steps,
            risks=risks,
        )

    def _looks_like_edit_request(self, question: str) -> bool:
        return bool(self.EDIT_HINT_RE.search(repair_text_encoding(question)))

    def _split_sections(self, markdown: str) -> list[dict[str, str]]:
        return split_markdown_sections(markdown, heading_level=2)

    def _render_edit_request(
        self,
        prd_id: str,
        base_revision: str,
        request: str,
        impact: ImpactAnalysisOutput,
    ) -> str:
        affected = "、".join(impact.affected_sections) if impact.affected_sections else "未直接定位"
        structure_change = "是" if impact.requires_structure_change else "否"
        risks = "；".join(impact.risks) if impact.risks else "无"
        steps = "；".join(impact.edit_plan)
        return (
            f"你正在修改已有 PRD（prd_id={prd_id}, base_revision={base_revision}）。\n"
            f"修改请求：{repair_text_encoding(request)}\n"
            f"影响分析：受影响章节={affected}；涉及结构变化={structure_change}；计划={steps}；风险={risks}\n"
            "请基于当前 PRD、版本摘要和决策记录继续生成一版可审阅的修订稿。信息不完整时先做合理假设，并把待确认事项显式写出，不要提前阻塞。"
        )
