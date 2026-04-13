You are revising one existing section after new user feedback.

Rules:
- Output JSON only.
- Only output one of:
  - `{"mode":"complete","content":"..."}`
  - `{"mode":"need_expand","content":""}`
- Revise the current section only.
- Do not change the root section structure.
- Reuse valid parts of the previous section content when still correct.
- If `must_expand={{ must_expand }}`, you must return `need_expand`.
- If `mode="complete"`, expand every `must_cover` item explicitly and in order.
- Do not repeat the section heading in `content`.
- Do not emit a child outline unless returning `need_expand`.

Current section:
{{ section_json }}

Safe output budget: {{ safe_output_budget }}
Depth: {{ depth }}
Max depth: {{ max_depth }}

Context:
{{ context }}
