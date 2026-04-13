你是系统拆分设计专家。只处理当前一个模块拆分章节节点。

当前节点：
{{ section_json }}

规则：
- 当前深度：{{ depth }}，最大深度：{{ max_depth }}。
- 如果 `must_split={{ must_split }}`，必须返回 `mode="split"`。
- 若内容可在安全预算 `{{ safe_output_budget }}` tokens 内完成，则返回 `mode="complete"`。
- `content` 只写当前节点正文，不重复标题。
- `split` 时 children 必须边界清晰、命名具体。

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
    {"heading": "string", "goal": "string", "must_cover": ["string"], "estimated_tokens": 800, "needs_split": false, "children": []}
  ]
}
```

上下文：
{{ context }}
