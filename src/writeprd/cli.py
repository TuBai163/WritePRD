from __future__ import annotations

from pathlib import Path

import typer

from writeprd.prd_agent import PRDAgentManager
from writeprd.references import prepare_reference_documents
from writeprd.webhook import FeishuWebhookServer
from writeprd.workflow import build_application


app = typer.Typer(add_completion=False, help="WritePRD local CLI agent")
prd_app = typer.Typer(add_completion=False, help="PRD revision history commands")
app.add_typer(prd_app, name="prd")


def _application(project_root: Path | None = None):
    return build_application(project_root)


def _prd_agent(project_root: Path | None = None) -> PRDAgentManager:
    return PRDAgentManager(_application(project_root))


@app.command()
def run(
    input: str = typer.Option(..., "--input", help="Initial requirement"),
    ref_file: list[Path] = typer.Option(None, "--ref-file", help="Project-local reference file"),
    title: str | None = typer.Option(None, "--title", help="Optional task title"),
    project_root: Path | None = typer.Option(None, "--project-root", help="Project root"),
) -> None:
    workflow = _application(project_root)
    reference_documents = prepare_reference_documents(
        workflow.services.config.project_root,
        ref_file or [],
        inline_threshold_tokens=workflow.services.config.app.reference_inline_threshold_tokens,
        summary_max_chars=workflow.services.config.app.reference_summary_max_chars,
    )
    state = workflow.run(input, title=title, reference_documents=reference_documents)
    typer.echo(f"{state.task_id} {state.status.value}")


@app.command()
def status(task_id: str, project_root: Path | None = typer.Option(None, "--project-root")) -> None:
    workflow = _application(project_root)
    state = workflow.load_state(task_id)
    typer.echo(f"task_id={state.task_id}")
    typer.echo(f"status={state.status.value}")
    typer.echo(f"current_stage={state.current_stage.value if state.current_stage else 'none'}")
    typer.echo(f"waiting_for_confirmation={state.waiting_for_confirmation}")
    if state.last_error:
        typer.echo(f"last_error={state.last_error}")


@app.command()
def reply(
    task_id: str,
    text: str = typer.Option(..., "--text", help="Reply text"),
    project_root: Path | None = typer.Option(None, "--project-root"),
) -> None:
    workflow = _application(project_root)
    state = workflow.reply(task_id, text)
    typer.echo(f"{state.task_id} {state.status.value}")


@app.command("reply-resume")
def reply_resume(
    task_id: str,
    text: str = typer.Option(..., "--text", help="Reply text"),
    no_resume: bool = typer.Option(False, "--no-resume", help="Only inject the reply without resuming execution"),
    project_root: Path | None = typer.Option(None, "--project-root"),
) -> None:
    workflow = _application(project_root)
    state = workflow.reply(task_id, text, auto_resume=not no_resume)
    typer.echo(f"{state.task_id} {state.status.value}")


@app.command()
def resume(task_id: str, project_root: Path | None = typer.Option(None, "--project-root")) -> None:
    workflow = _application(project_root)
    state = workflow.resume(task_id)
    typer.echo(f"{state.task_id} {state.status.value}")


@app.command()
def cancel(task_id: str, project_root: Path | None = typer.Option(None, "--project-root")) -> None:
    workflow = _application(project_root)
    state = workflow.cancel(task_id)
    typer.echo(f"{state.task_id} {state.status.value}")


@app.command()
def logs(task_id: str, project_root: Path | None = typer.Option(None, "--project-root")) -> None:
    workflow = _application(project_root)
    typer.echo(workflow.logs(task_id))


@app.command("serve-webhook")
def serve_webhook(project_root: Path | None = typer.Option(None, "--project-root")) -> None:
    workflow = _application(project_root)
    FeishuWebhookServer(workflow).serve_forever()


@prd_app.command("create")
def prd_create(
    input: str = typer.Option(..., "--input", help="Initial requirement"),
    ref_file: list[Path] = typer.Option(None, "--ref-file", help="Project-local reference file"),
    title: str | None = typer.Option(None, "--title", help="Optional PRD title"),
    project_root: Path | None = typer.Option(None, "--project-root", help="Project root"),
) -> None:
    agent = _prd_agent(project_root)
    reference_documents = prepare_reference_documents(
        agent.workflow.services.config.project_root,
        ref_file or [],
        inline_threshold_tokens=agent.workflow.services.config.app.reference_inline_threshold_tokens,
        summary_max_chars=agent.workflow.services.config.app.reference_summary_max_chars,
    )
    state, prd_id, session = agent.create(
        input,
        title=title,
        reference_documents=reference_documents,
    )
    typer.echo(f"prd_id={prd_id}")
    typer.echo(f"session_id={session.session_id}")
    typer.echo(f"task_id={state.task_id}")
    typer.echo(f"status={state.status.value}")


@prd_app.command("list")
def prd_list(project_root: Path | None = typer.Option(None, "--project-root", help="Project root")) -> None:
    workflow = _application(project_root)
    for item in workflow.services.prds.list_documents():
        typer.echo(
            f"{item.prd_id} title={item.title} status={item.status.value} current_revision={item.current_revision or 'none'}"
        )


@prd_app.command("show")
def prd_show(
    prd_id: str,
    revision: str | None = typer.Option(None, "--revision", help="Specific revision, defaults to current"),
    project_root: Path | None = typer.Option(None, "--project-root", help="Project root"),
) -> None:
    workflow = _application(project_root)
    typer.echo(workflow.services.prds.read_prd_markdown(prd_id, revision=revision))


@prd_app.command("edit")
def prd_edit(
    prd_id: str,
    input: str = typer.Option(..., "--input", help="Edit request"),
    project_root: Path | None = typer.Option(None, "--project-root", help="Project root"),
) -> None:
    agent = _prd_agent(project_root)
    state, session, impact = agent.edit(prd_id, input)
    typer.echo(f"prd_id={prd_id}")
    typer.echo(f"session_id={session.session_id}")
    typer.echo(f"base_revision={session.base_revision or 'none'}")
    typer.echo(f"task_id={state.task_id}")
    typer.echo(f"status={state.status.value}")
    if impact.affected_sections:
        typer.echo(f"affected_sections={','.join(impact.affected_sections)}")


@prd_app.command("ask")
def prd_ask(
    prd_id: str,
    question: str = typer.Option(..., "--question", help="Question about the PRD"),
    revision: str | None = typer.Option(None, "--revision", help="Specific revision, defaults to current"),
    project_root: Path | None = typer.Option(None, "--project-root", help="Project root"),
) -> None:
    agent = _prd_agent(project_root)
    answer, session = agent.ask(prd_id, question, revision=revision)
    typer.echo(answer.answer)
    typer.echo(f"session_id={session.session_id}")
    if answer.cited_sections:
        typer.echo(f"cited_sections={','.join(answer.cited_sections)}")
    if answer.confidence:
        typer.echo(f"confidence={answer.confidence}")


@prd_app.command("history")
def prd_history(
    prd_id: str,
    project_root: Path | None = typer.Option(None, "--project-root", help="Project root"),
) -> None:
    workflow = _application(project_root)
    for item in workflow.services.prds.read_revision_history(prd_id):
        typer.echo(
            f"{item.revision} created_at={item.created_at.isoformat()} "
            f"base_revision={item.base_revision or 'none'} "
            f"change_intent={item.change_intent} "
            f"affected_sections={','.join(item.affected_sections)}"
        )
