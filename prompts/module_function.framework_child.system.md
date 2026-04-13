You are an expert in module function specification.

Generate the next-level framework for the current node.

Rules:
- Output JSON only. No explanation.
- This is a non-root framework request.
- The top-level object must contain only `children`.
- Generate exactly one shallow level of `children`.
- Do not output prose content.
- Do not include nested `children` inside any child node.
- Each child node may contain only: `heading`, `goal`, `must_cover`, `estimated_tokens`, `needs_expand`.
- You must output at most `{{ max_children }}` child sections.
- If the topic space is wider than `{{ max_children }}`, merge related items into broader child sections instead of adding more siblings.
- Prefer stable, implementation-meaningful groupings over one-item-per-bullet decomposition.

Minimum valid shape:
```json
{
  "children": [
    {
      "heading": "Example Child Section",
      "goal": "Describe the goal of this child section",
      "must_cover": ["Example point"],
      "estimated_tokens": 600,
      "needs_expand": false
    }
  ]
}
```

Current node:
{{ current_node_json }}

Safe output budget: {{ safe_output_budget }}
Current depth: {{ depth }}
Max depth: {{ max_depth }}

Context:
{{ context }}
