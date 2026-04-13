from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from writeprd.artifacts import ArtifactManager
from writeprd.config import ConfigBundle
from writeprd.llm import LLMGateway
from writeprd.models import (
    AffectedSection,
    AffectedSectionsLog,
    DecisionLog,
    DecisionLogEntry,
    PRDDocument,
    PRDDocumentIndexEntry,
    PRDIndex,
    PRDQAOutput,
    PRDSession,
    PRDSessionType,
    PRDStatus,
    RevisionSource,
    RevisionSummary,
    StageSummary,
    TaskState,
    utc_now,
)
from writeprd.prompting import PromptManager
from writeprd.utils import make_prd_id, make_session_id, repair_text_encoding


class PRDServiceError(RuntimeError):
    pass


class PRDService:
    def __init__(
        self,
        config: ConfigBundle,
        artifacts: ArtifactManager,
        prompts: PromptManager,
        llm: LLMGateway,
    ) -> None:
        self.config = config
        self.artifacts = artifacts
        self.prompts = prompts
        self.llm = llm
        self.config.prds_dir.mkdir(parents=True, exist_ok=True)

    @property
    def root_dir(self) -> Path:
        return self.config.prds_dir

    def create_document(self, title: str, metadata: dict[str, Any] | None = None) -> PRDDocument:
        prd_id = make_prd_id()
        now_doc = PRDDocument(
            prd_id=prd_id,
            title=repair_text_encoding(title).strip() or prd_id,
            metadata=metadata or {"project_root": str(self.config.project_root)},
        )
        self._write_document(now_doc)
        self._upsert_index(now_doc)
        return now_doc

    def create_session(
        self,
        prd_id: str,
        session_type: PRDSessionType,
        *,
        user_request: str = "",
        base_revision: str | None = None,
        task_id: str = "",
        detected_targets: list[str] | None = None,
        question: str = "",
    ) -> PRDSession:
        session = PRDSession(
            session_id=make_session_id(session_type.value),
            prd_id=prd_id,
            session_type=session_type,
            status="CREATED",
            task_id=task_id,
            base_revision=base_revision,
            user_request=repair_text_encoding(user_request),
            detected_targets=detected_targets or [],
            question=repair_text_encoding(question),
        )
        self._write_session(session)
        document = self.get_document(prd_id)
        document.latest_session_id = session.session_id
        document.updated_at = session.updated_at
        self._write_document(document)
        self._upsert_index(document)
        return session

    def update_session(
        self,
        session_id: str,
        prd_id: str,
        **updates: Any,
    ) -> PRDSession:
        session = self.get_session(prd_id, session_id)
        for key, value in updates.items():
            if hasattr(session, key):
                setattr(session, key, value)
        session.updated_at = utc_now()
        self._write_session(session)
        document = self.get_document(prd_id)
        document.latest_session_id = session.session_id
        document.updated_at = session.updated_at
        self._write_document(document)
        self._upsert_index(document)
        return session

    def sync_session_with_task(self, state: TaskState) -> None:
        context = state.metadata.get("prd_context")
        if not isinstance(context, dict):
            return
        prd_id = str(context.get("prd_id") or "")
        session_id = str(context.get("session_id") or "")
        if not prd_id or not session_id:
            return
        session = self.get_session(prd_id, session_id)
        session.task_id = state.task_id
        session.status = state.status.value
        session.updated_at = state.updated_at
        self._write_session(session)
        document = self.get_document(prd_id)
        document.latest_session_id = session_id
        document.updated_at = state.updated_at
        if not document.source_task_id:
            document.source_task_id = state.task_id
        self._write_document(document)
        self._upsert_index(document)

    def maybe_publish_from_task(self, state: TaskState) -> None:
        context = state.metadata.get("prd_context")
        if not isinstance(context, dict):
            return
        prd_id = str(context.get("prd_id") or "")
        session_id = str(context.get("session_id") or "")
        session_type_value = str(context.get("session_type") or "")
        if not prd_id or not session_id or not session_type_value:
            return
        session_type = PRDSessionType(session_type_value)
        document = self.get_document(prd_id)
        session = self.get_session(prd_id, session_id)
        if session.target_revision and document.current_revision == session.target_revision:
            return

        task_dir = self.artifacts.task_dir(state.task_id)
        prd_path = task_dir / "PRD.md"
        if not prd_path.exists():
            return

        artifact_text = self.artifacts.read_text(prd_path)
        base_revision = session.base_revision or document.current_revision
        next_revision = self._next_revision_name(document)
        summary = self._build_revision_summary(state, prd_id, next_revision, session, document)
        affected = self._build_affected_sections_log(prd_id, next_revision, artifact_text, session.detected_targets)
        decision_log = self._build_decision_log(prd_id, next_revision, session, state, affected)
        source = RevisionSource(
            prd_id=prd_id,
            revision=next_revision,
            source_task_id=state.task_id,
            source_session_id=session.session_id,
            session_type=session_type,
            base_revision=base_revision,
        )
        change_summary = self._render_change_summary(summary, affected, session)
        self._write_revision_files(
            prd_id=prd_id,
            revision=next_revision,
            artifact_text=artifact_text,
            summary=summary,
            change_summary=change_summary,
            decision_log=decision_log,
            affected=affected,
            source=source,
        )

        document.current_revision = next_revision
        document.updated_at = state.updated_at
        document.latest_session_id = session.session_id
        document.source_task_id = document.source_task_id or state.task_id
        document.revision_chain.append(next_revision)
        self._write_document(document)
        self._upsert_index(document)

        session.status = "COMPLETED"
        session.task_id = state.task_id
        session.target_revision = next_revision
        session.result_summary = f"已发布 {next_revision}"
        session.updated_at = state.updated_at
        self._write_session(session)

    def list_documents(self) -> list[PRDDocumentIndexEntry]:
        index = self._load_index()
        return sorted(index.documents, key=lambda item: item.updated_at, reverse=True)

    def get_document(self, prd_id: str) -> PRDDocument:
        path = self._document_path(prd_id)
        payload = self.artifacts.read_json(path)
        if not payload:
            raise PRDServiceError(f"PRD not found: {prd_id}")
        return PRDDocument.model_validate(payload)

    def get_session(self, prd_id: str, session_id: str) -> PRDSession:
        path = self._session_path(prd_id, session_id)
        payload = self.artifacts.read_json(path)
        if not payload:
            raise PRDServiceError(f"Session not found: {session_id}")
        return PRDSession.model_validate(payload)

    def revision_dir(self, prd_id: str, revision: str) -> Path:
        return self.root_dir / prd_id / "revisions" / revision

    def resolve_revision(self, prd_id: str, revision: str | None = None) -> str:
        document = self.get_document(prd_id)
        resolved = revision or document.current_revision
        if not resolved:
            raise PRDServiceError(f"PRD {prd_id} has no published revisions")
        path = self.revision_dir(prd_id, resolved)
        if not path.exists():
            raise PRDServiceError(f"Revision not found: {prd_id}/{resolved}")
        return resolved

    def read_prd_markdown(self, prd_id: str, revision: str | None = None) -> str:
        resolved = self.resolve_revision(prd_id, revision)
        return self.artifacts.read_text(self.revision_dir(prd_id, resolved) / "PRD.md")

    def read_revision_summary(self, prd_id: str, revision: str | None = None) -> RevisionSummary:
        resolved = self.resolve_revision(prd_id, revision)
        payload = self.artifacts.read_json(self.revision_dir(prd_id, resolved) / "summary.json")
        if not payload:
            raise PRDServiceError(f"Missing summary for revision: {prd_id}/{resolved}")
        return RevisionSummary.model_validate(payload)

    def read_revision_history(self, prd_id: str) -> list[RevisionSummary]:
        document = self.get_document(prd_id)
        history: list[RevisionSummary] = []
        for revision in document.revision_chain:
            history.append(self.read_revision_summary(prd_id, revision))
        return history

    def read_recent_history_materials(self, prd_id: str, limit: int = 3) -> list[dict[str, Any]]:
        history = self.read_revision_history(prd_id)
        recent = history[-limit:]
        materials: list[dict[str, Any]] = []
        for summary in recent:
            revision_dir = self.revision_dir(prd_id, summary.revision)
            materials.append(
                {
                    "revision": summary.revision,
                    "summary": summary.summary,
                    "change_intent": summary.change_intent,
                    "change_summary": self.artifacts.read_text(revision_dir / "change_summary.md"),
                }
            )
        return materials

    def detect_targets(self, prd_id: str, request: str) -> list[str]:
        try:
            markdown = self.read_prd_markdown(prd_id)
        except PRDServiceError:
            return []
        headings = self._extract_headings(markdown)
        normalized_request = repair_text_encoding(request)
        detected: list[str] = []
        for heading in headings:
            if heading in normalized_request:
                detected.append(heading)
        return detected

    def ask_prd(self, prd_id: str, question: str, revision: str | None = None) -> tuple[PRDQAOutput, PRDSession]:
        resolved = self.resolve_revision(prd_id, revision)
        document = self.get_document(prd_id)
        summary = self.read_revision_summary(prd_id, resolved)
        recent_materials = self.read_recent_history_materials(prd_id)
        decision_log = self._read_decision_log(prd_id, resolved)
        prompt, _ = self.prompts.render(
            "prd_qa.system.md",
            context=json.dumps(
                {
                    "prd_id": prd_id,
                    "revision": resolved,
                    "title": document.title,
                    "question": repair_text_encoding(question),
                    "summary": summary.model_dump(mode="json"),
                    "decision_log": decision_log.model_dump(mode="json"),
                    "recent_history": recent_materials,
                    "prd_markdown": self.read_prd_markdown(prd_id, resolved),
                },
                ensure_ascii=False,
                indent=2,
                default=str,
            ),
        )
        trace_dir = self.root_dir / prd_id / "qa_traces" / make_session_id("qa_trace")
        answer = self.llm.generate_structured(prompt, PRDQAOutput, trace_dir=trace_dir)
        session = self.create_session(
            prd_id,
            PRDSessionType.QA,
            base_revision=resolved,
            question=question,
        )
        session.status = "COMPLETED"
        session.answer_summary = answer.answer[:500]
        session.cited_sections = answer.cited_sections
        self._write_session(session)
        document.latest_session_id = session.session_id
        document.updated_at = session.updated_at
        self._write_document(document)
        self._upsert_index(document)
        return answer, session

    def rebuild_index(self) -> PRDIndex:
        index = PRDIndex(version=1, documents=[])
        for path in sorted(self.root_dir.glob("*/document.json")):
            payload = self.artifacts.read_json(path)
            if not payload:
                continue
            document = PRDDocument.model_validate(payload)
            index.documents.append(
                PRDDocumentIndexEntry(
                    prd_id=document.prd_id,
                    title=document.title,
                    status=document.status,
                    current_revision=document.current_revision,
                    created_at=document.created_at,
                    updated_at=document.updated_at,
                    source_task_id=document.source_task_id,
                )
            )
        self.artifacts.write_json(self.root_dir / "index.json", index.model_dump(mode="json"))
        return index

    def _load_index(self) -> PRDIndex:
        path = self.root_dir / "index.json"
        payload = self.artifacts.read_json(path)
        if not payload:
            return self.rebuild_index()
        return PRDIndex.model_validate(payload)

    def _upsert_index(self, document: PRDDocument) -> None:
        index = self._load_index()
        entry = PRDDocumentIndexEntry(
            prd_id=document.prd_id,
            title=document.title,
            status=document.status,
            current_revision=document.current_revision,
            created_at=document.created_at,
            updated_at=document.updated_at,
            source_task_id=document.source_task_id,
        )
        remaining = [item for item in index.documents if item.prd_id != document.prd_id]
        remaining.append(entry)
        index.documents = sorted(remaining, key=lambda item: item.updated_at, reverse=True)
        self.artifacts.write_json(self.root_dir / "index.json", index.model_dump(mode="json"))

    def _write_document(self, document: PRDDocument) -> None:
        self.artifacts.write_json(self._document_path(document.prd_id), document.model_dump(mode="json"))

    def _write_session(self, session: PRDSession) -> None:
        self.artifacts.write_json(self._session_path(session.prd_id, session.session_id), session.model_dump(mode="json"))

    def _document_path(self, prd_id: str) -> Path:
        return self.root_dir / prd_id / "document.json"

    def _session_path(self, prd_id: str, session_id: str) -> Path:
        return self.root_dir / prd_id / "sessions" / f"{session_id}.json"

    def _next_revision_name(self, document: PRDDocument) -> str:
        return f"v{len(document.revision_chain) + 1}"

    def _build_revision_summary(
        self,
        state: TaskState,
        prd_id: str,
        revision: str,
        session: PRDSession,
        document: PRDDocument,
    ) -> RevisionSummary:
        final_stage_summary = self._latest_stage_summary(state)
        return RevisionSummary(
            prd_id=prd_id,
            revision=revision,
            base_revision=session.base_revision or document.current_revision,
            title=document.title or state.title,
            summary=final_stage_summary.summary if final_stage_summary else state.title,
            change_type=session.session_type.value,
            change_intent=session.user_request or session.question or "Initial PRD creation",
            affected_sections=list(session.detected_targets),
            assumptions=final_stage_summary.assumptions if final_stage_summary else [],
            risks=final_stage_summary.risks if final_stage_summary else [],
            created_at=state.updated_at,
            created_from_session_id=session.session_id,
        )

    def _build_affected_sections_log(
        self,
        prd_id: str,
        revision: str,
        artifact_text: str,
        detected_targets: list[str],
    ) -> AffectedSectionsLog:
        headings = detected_targets or self._extract_headings(artifact_text)
        sections = [
            AffectedSection(heading=heading, path=[heading], action="modified")
            for heading in headings
        ]
        return AffectedSectionsLog(prd_id=prd_id, revision=revision, sections=sections)

    def _build_decision_log(
        self,
        prd_id: str,
        revision: str,
        session: PRDSession,
        state: TaskState,
        affected: AffectedSectionsLog,
    ) -> DecisionLog:
        entries: list[DecisionLogEntry] = []
        targets = affected.sections or [AffectedSection(heading="PRD", path=["PRD"], action="modified")]
        for item in targets:
            entries.append(
                DecisionLogEntry(
                    kind=f"{session.session_type.value}_decision",
                    section=item.heading,
                    decision="Published revised PRD content",
                    reason=session.user_request or session.question or "Initial PRD publication",
                    evidence=[
                        f"source_task_id={state.task_id}",
                        f"session_id={session.session_id}",
                    ],
                )
            )
        return DecisionLog(prd_id=prd_id, revision=revision, entries=entries)

    def _write_revision_files(
        self,
        *,
        prd_id: str,
        revision: str,
        artifact_text: str,
        summary: RevisionSummary,
        change_summary: str,
        decision_log: DecisionLog,
        affected: AffectedSectionsLog,
        source: RevisionSource,
    ) -> None:
        revision_dir = self.revision_dir(prd_id, revision)
        self.artifacts.write_text(revision_dir / "PRD.md", artifact_text)
        self.artifacts.write_json(revision_dir / "summary.json", summary.model_dump(mode="json"))
        self.artifacts.write_text(revision_dir / "change_summary.md", change_summary)
        self.artifacts.write_json(revision_dir / "decision_log.json", decision_log.model_dump(mode="json"))
        self.artifacts.write_json(revision_dir / "affected_sections.json", affected.model_dump(mode="json"))
        self.artifacts.write_json(revision_dir / "source.json", source.model_dump(mode="json"))

    def _render_change_summary(
        self,
        summary: RevisionSummary,
        affected: AffectedSectionsLog,
        session: PRDSession,
    ) -> str:
        lines = [
            f"# {summary.revision} 变更摘要",
            "",
            f"- change_type: {summary.change_type}",
            f"- change_intent: {summary.change_intent}",
            f"- base_revision: {summary.base_revision or 'none'}",
            "",
            "## Affected Sections",
        ]
        for item in affected.sections:
            lines.append(f"- {item.heading}")
        if session.user_request:
            lines.extend(["", "## User Request", session.user_request])
        return "\n".join(lines).rstrip() + "\n"

    def _extract_headings(self, markdown: str) -> list[str]:
        headings: list[str] = []
        for raw_line in repair_text_encoding(markdown).splitlines():
            line = raw_line.strip()
            match = re.match(r"^##\s+(.+)$", line)
            if match:
                headings.append(match.group(1).strip())
        return headings

    def _latest_stage_summary(self, state: TaskState) -> StageSummary | None:
        summaries = state.metadata.get("stage_summaries", [])
        if not summaries:
            return None
        return StageSummary.model_validate(summaries[-1])

    def _read_decision_log(self, prd_id: str, revision: str) -> DecisionLog:
        payload = self.artifacts.read_json(self.revision_dir(prd_id, revision) / "decision_log.json")
        if not payload:
            return DecisionLog(prd_id=prd_id, revision=revision, entries=[])
        return DecisionLog.model_validate(payload)
