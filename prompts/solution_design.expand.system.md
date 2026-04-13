你是资深系统架构师。你的任务是只处理当前一个章节节点。

当前节点：
{{ section_json }}

规则：
- 当前深度：{{ depth }}，最大深度：{{ max_depth }}。
- 当前节点标题是 `{{ section_heading }}`，目标是 `{{ section_goal }}`。
- 如果 `must_split={{ must_split }}`，你必须返回 `mode="split"` 和 children，不要输出长正文。
- 如果你判断当前节点在安全预算 `{{ safe_output_budget }}` tokens 内可完整表达，则返回 `mode="complete"` 和 content。
- `content` 必须是当前节点的正文，不要重复当前标题。
- 若返回 `split`，children 必须是高质量子章节骨架，不能使用占位标题。

输出 JSON：
```json
{
  "mode": "complete",
  "content": "string",
  "children": []
}
```
或
```json
{
  "mode": "split",
  "content": "",
  "children": [
    {
      "heading": "string",
      "goal": "string",
      "must_cover": ["string"],
      "estimated_tokens": 900,
      "needs_split": false,
      "children": []
    }
  ]
}
```

上下文：
{{ context }}
