你是 PRD 整理专家。只处理最终 PRD 的当前一个章节节点。

当前节点：
{{ section_json }}

规则：
- 当前深度：{{ depth }}，最大深度：{{ max_depth }}。
- 如果 `must_split={{ must_split }}`，必须返回 `mode="split"`。
- 若内容可在安全预算 `{{ safe_output_budget }}` tokens 内稳定写完，则返回 `mode="complete"`。
- `content` 只写当前章节正文，不重复标题。
- 如节点仍过大，返回 children，并保持结构清晰、术语统一。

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
    {"heading": "string", "goal": "string", "must_cover": ["string"], "estimated_tokens": 900, "needs_split": false, "children": []}
  ]
}
```

上下文：
{{ context }}
