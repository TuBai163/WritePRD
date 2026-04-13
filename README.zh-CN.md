# WritePRD

WritePRD 是一个本地跑的 PRD Agent。

你丢给它一个产品想法，它会按阶段往下干活，像一个终于学会按流程办事的小妖怪：

`需求理解 -> 方案设计 -> Roadmap -> 模块拆分 -> 模块功能 -> 最终 PRD`

每一阶段都会落盘 Markdown、保存状态、跑 tradeoff review 和 quality check，还会在关键节点通过飞书或手动回复来找你拍板。它现在也比以前稳多了，至少不再那么热衷于原地把整棵文档树掀翻重来。

## 它现在会干嘛

- 固定阶段推进，不再自由发挥到天边
- 递归阶段使用稳定一级目录，不会随手长出第 9 个兄弟章节
- 用户补充后默认走增量修订，只改受影响章节，不整阶段重掷骰子
- 每阶段都产出 Markdown、运行日志和状态快照
- `open_questions` 会先分流：
  - 真需要用户拍板的，才问用户
  - 技术选型类问题，优先走 research
  - 内部实现细节和推测性废话，尽量拦在系统里
- `agent reply` 默认自动继续执行，通常不需要你每次再手动 `resume`
- 支持飞书 webhook 和手动回复兜底
- 支持 PRD revision history：创建、查看、编辑、追问、看历史

## 环境要求

- Python 3.13+
- 一个 OpenRouter 账号，或其他 OpenAI-compatible 模型接口
- 一个能发消息的飞书应用

## 安装

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e .[dev]
```

## 配置

先从 [`.env.example`](../.env.example) 复制一份：

```powershell
Copy-Item .env.example .env
```

至少建议先配这些：

```dotenv
OPENROUTER_API_KEY=your_openrouter_api_key
FEISHU_APP_SECRET=your_feishu_app_secret
FEISHU_VERIFICATION_TOKEN=your_feishu_verification_token
```

然后再按需调整：

- [`config/app_config.yaml`](../config/app_config.yaml)
- [`config/model_config.yaml`](../config/model_config.yaml)
- [`config/feishu_config.yaml`](../config/feishu_config.yaml)

几个当前比较关键的开关：

- `reply_auto_resume: true`
  你回复完，任务默认自己接着跑，不用你追着喊“继续继续”。
- `research_enabled: false`
  research 能力已经接好了，但默认关闭；想让它先查资料再少烦你，可以打开。
- `research_trigger_mode: blocked_question_only`
  当前策略比较克制，只在模型准备因为问题卡住时才触发 research。

英文版见根目录 [`README.md`](../README.md)。

## 快速开跑

```powershell
agent run --input "我想做一个给 AI coding 用的 PRD agent"
agent status <task_id>
agent reply <task_id> --text "confirm"
agent logs <task_id>
agent serve-webhook
```

如果任务真的停在可恢复态，再用：

```powershell
agent resume <task_id>
```

正常情况下，`agent reply` 已经会自动推进，所以 `resume` 更像救援工具，不是日常咒语。

## 常用命令

### 工作流命令

```powershell
agent run --input "做一个 AI 陪伴玩偶产品"
agent status <task_id>
agent reply <task_id> --text "supplement: 默认 Wi-Fi，MVP 先不做离线"
agent reply-resume <task_id> --text "modify: 调整模块边界" --no-resume
agent resume <task_id>
agent logs <task_id>
agent cancel <task_id>
agent serve-webhook
```

### PRD Revision 命令

```powershell
agent prd create --input "做一个 AI coding PRD agent"
agent prd list
agent prd show <prd_id>
agent prd edit <prd_id> --input "把飞书集成拆成独立模块"
agent prd ask <prd_id> --question "这个版本的接口边界是什么？"
agent prd history <prd_id>
```

## 运行产物

每次任务都会在 `runs/{task_id}` 下留下自己的小脚印，常见包括：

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

换句话说，它不只给结果，还把自己一路怎么折腾过来的痕迹也留给你看。

## 当前行为说明

### 关于“问用户”

现在的目标不是“想到一个问题就立刻发消息骚扰用户”，而是：

- 能自己推理的，自己推理
- 能 research 的，先 research
- 真需要拍板的，再问用户

所以理想状态下，像技术选型问题，它更应该给你：

- 备选方案
- 推荐方案
- 推荐理由
- 引用来源

而不是把球一脚踢回给你。

### 关于“修改后重跑”

递归阶段现在按两段式处理：

1. 首次生成：按阶段模板确定一级章节
2. 后续补充或修改：默认增量修订，只改受影响章节

目的很朴素：别让一个小补充把整棵树又摇散了。

## 当前边界

这版已经能比较稳地跑完整条主链路，但也别把它想成全知全能的 PRD 小精灵。

当前不主打这些：

- 多用户编排
- GUI
- 复杂协同审批流
- 需要登录的网站研究
- 付费数据库抓取
- 长连接接收飞书事件作为默认模式

## 一句话总结

WritePRD 现在是一个“会分阶段写文档、会留痕、会回头改、关键时刻会来敲你、但比以前少瞎问”的本地 PRD Agent。

它不保证永远优雅，但至少现在已经没那么爱原地表演翻车了。
