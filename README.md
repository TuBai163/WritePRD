# WritePRD

WritePRD is a local PRD agent.

You toss in a product idea, and it marches through a staged workflow like a diligent little gremlin:

`Requirement Understanding -> Solution Design -> Roadmap -> Module Split -> Module Function -> Final PRD`

Each stage writes Markdown artifacts, persists state, runs tradeoff and quality reviews, and asks for confirmation through Feishu or manual replies when needed. It is also much less dramatic now, which means fewer random collapses and fewer "surprise, I rebuilt the whole tree again" moments.

## What It Does Now

- Runs through a fixed staged workflow instead of free-form wandering
- Keeps root sections stable in recursive stages, so it does not casually invent a ninth sibling section
- Uses incremental revision after user feedback, so it rewrites affected sections instead of rerolling the whole stage
- Writes Markdown artifacts, runtime logs, and state snapshots for every stage
- Triage open questions before bothering the user:
  - real user decisions go to the user
  - technical option questions go to research first
  - internal implementation noise should stay inside the system
- `agent reply` auto-resumes by default, so you usually do not need to chant `resume` after every reply
- Supports Feishu webhook input and manual reply fallback
- Supports PRD revision history: create, show, edit, ask, history

## Requirements

- Python 3.13+
- An OpenRouter account, or another OpenAI-compatible model endpoint
- A Feishu app that can send messages

## Install

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e .[dev]
```

## Configuration

Start by copying [`.env.example`](.env.example):

```powershell
Copy-Item .env.example .env
```

At minimum, you will usually want:

```dotenv
OPENROUTER_API_KEY=your_openrouter_api_key
FEISHU_APP_SECRET=your_feishu_app_secret
FEISHU_VERIFICATION_TOKEN=your_feishu_verification_token
WRITEPRD_FEISHU_APP_ID=your_feishu_app_id
WRITEPRD_FEISHU_RECEIVE_ID=your_feishu_receive_id
```

Then adjust these files as needed:

- [`config/app_config.yaml`](config/app_config.yaml)
- [`config/model_config.yaml`](config/model_config.yaml)
- [`config/feishu_config.yaml`](config/feishu_config.yaml)

Useful switches worth noticing:

- `reply_auto_resume: true`
  After you reply, the task usually keeps going on its own instead of staring at you dramatically.
- `research_enabled: false`
  Research support is wired in, but off by default. Turn it on if you want fewer "please decide this technical thing for me" moments.
- `research_trigger_mode: blocked_question_only`
  The current strategy is intentionally conservative: research kicks in when the model is about to block on a question.

For the Chinese version, see [`docs/README.zh-CN.md`](docs/README.zh-CN.md).

## Quick Start

```powershell
agent run --input "I want a PRD agent for AI coding projects"
agent status <task_id>
agent reply <task_id> --text "confirm"
agent logs <task_id>
agent serve-webhook
```

If a task truly lands in a resumable idle state, then use:

```powershell
agent resume <task_id>
```

In normal flows, `agent reply` already auto-continues, so `resume` is now more of a rescue tool than a daily ritual.

## Commands

### Workflow Commands

```powershell
agent run --input "Build an AI companion toy product"
agent status <task_id>
agent reply <task_id> --text "supplement: default to Wi-Fi, no offline mode for MVP"
agent reply-resume <task_id> --text "modify: adjust module boundaries" --no-resume
agent resume <task_id>
agent logs <task_id>
agent cancel <task_id>
agent serve-webhook
```

### PRD Revision Commands

```powershell
agent prd create --input "Build a PRD agent for AI coding"
agent prd list
agent prd show <prd_id>
agent prd edit <prd_id> --input "Split Feishu integration into an isolated module"
agent prd ask <prd_id> --question "What are the interface boundaries in this revision?"
agent prd history <prd_id>
```

## Runtime Artifacts

Every task leaves a neat little trail under `runs/{task_id}`. Common artifacts include:

- `state.json`
- `runtime_log.jsonl`
- `open_questions.md`
- `research_findings.md`
- `stage_summaries.md`
- `02_方案设计.md`
- `03_roadmap设计.md`
- `04_模块拆分.md`
- `05_模块功能撰写.md`
- `PRD.md`
- `llm_traces/`

So yes, it gives you the result, but it also leaves enough breadcrumbs to explain how it got there.

## Current Behavior

### About Asking the User

The current goal is not "think of a question, immediately fire it at the user."

The intended order is:

- if the agent can reason it out, it should reason it out
- if it can research it, it should research it first
- only true product decisions should reach the user

So for technical choices, the preferred output is:

- alternatives
- a recommendation
- reasons for that recommendation
- citations

Instead of punting the ball straight back to you.

### About Re-running After Feedback

Recursive stages now follow a two-step pattern:

1. First pass: generate using a stable stage template
2. Later feedback: revise affected sections incrementally

The idea is simple: one small user supplement should not be allowed to kick the whole document tree down the stairs.

## Current Boundaries

This version can run the main PRD workflow fairly reliably, but it is still not an omniscient document goblin.

Not the main focus right now:

- multi-user orchestration
- GUI
- complex approval workflows
- research behind login walls
- paid databases
- long-connection Feishu event reception as the default mode

## In One Line

WritePRD is now a local PRD agent that writes in stages, keeps receipts, revises instead of panicking, nudges you when needed, and is finally a little less addicted to self-inflicted chaos.
