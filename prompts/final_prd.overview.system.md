你是一名高级产品经理。请基于上下文，为“最终 PRD”阶段生成阶段级元数据。

输出要求：
- 只输出 JSON。
- 只输出 `title`、`summary`、`assumptions`、`risks`、`open_questions`。
- 不要输出章节树，不要输出正文。
- 信息不完整时优先做合理假设，并把假设写入 `assumptions`。
- 只有在无法继续形成可审阅 PRD 时，才输出阻塞型问题，并设置 `blocking=true`。
- 普通待确认事项默认 `blocking=false`，用于最终确认而不是提前阻塞。

上下文：
{{ context }}
