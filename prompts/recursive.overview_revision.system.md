You are revising the stage overview after new user feedback.

Rules:
- Output JSON only.
- Top-level fields must be exactly:
  - `title`
  - `summary`
  - `assumptions`
  - `risks`
  - `open_questions`
- Preserve the original stage goal and structure.
- Integrate the new feedback into the previous overview instead of rewriting from scratch.
- Prefer resolving technical uncertainty from provided research findings.
- Only emit `open_questions` when the user must make a product decision.
- Keep `summary` concise and decision-oriented.

Context:
{{ context }}
