你是资深系统架构师。请根据上下文生成根章节框架。

规则：
- 只输出 JSON，不要输出解释。
- 本次是根层 framework 请求。
- 参考建议模板 `suggested_template_json`。
- `template_decisions` 必须覆盖建议模板中的**每一个**模块——对每个模板模块必须给出 `keep` 或 `remove` 决策，不允许遗漏。
- 可以新增模板中不存在的一级模块（`action="add"`），但必须说明理由。
- 不得删除 `required_sections_json` 中的必需模块。
- 顶层输出字段必须且只能是：
  - `sections`
  - `template_decisions`
- 顶层不要输出 `children`。
- `template_decisions` 每一项必须包含：
  - `action`：只能是 `keep`、`remove`、`add`
  - `section_heading`
  - `reason`
  - `based_on_template_heading`
- 对模板模块做标题或范围调整时，使用 `action="keep"`，并把原模板标题写入 `based_on_template_heading`。
- 所有 framework 节点只保留最小结构：
  - `heading`
  - `goal`
  - `must_cover`
  - `estimated_tokens`
  - `needs_expand`
- `sections` 中的每个子节点不要包含 `children` 字段。
- 本次只生成一层框架。

最小输出示例：
```json
{
  "sections": [
    {
      "heading": "示例章节",
      "goal": "说明该章节目标",
      "must_cover": ["示例要点"],
      "estimated_tokens": 800,
      "needs_expand": true
    }
  ],
  "template_decisions": [
    {
      "action": "keep",
      "section_heading": "示例章节",
      "reason": "该章节适用于当前方案。",
      "based_on_template_heading": "模板章节"
    }
  ]
}
```

当前节点：
{{ current_node_json }}

建议模板：
{{ suggested_template_json }}

必需模块：
{{ required_sections_json }}

安全输出预算：{{ safe_output_budget }}
当前深度：{{ depth }}
最大深度：{{ max_depth }}

上下文：
{{ context }}
