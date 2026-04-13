from __future__ import annotations

from pathlib import Path
import re

from writeprd.utils import estimate_tokens, repair_text_encoding


SUMMARY_KEYWORDS = (
    "目标",
    "背景",
    "范围",
    "架构",
    "流程",
    "模块",
    "功能",
    "接口",
    "数据",
    "状态",
    "依赖",
    "约束",
    "风险",
    "验收",
    "mvp",
    "roadmap",
    "api",
)
NOISE_KEYWORDS = ("版本", "修订", "变更", "更新记录", "changelog", "目录", "附录")


def summarize_text(text: str, max_chars: int = 4000, max_sections: int = 8) -> str:
    normalized = repair_text_encoding(text).replace("\r\n", "\n")
    blocks = _extract_summary_blocks(normalized)
    ranked = sorted(blocks, key=lambda item: (-item["score"], item["order"]))
    selected: list[str] = []
    used_chars = 0
    for item in ranked:
        candidate = item["content"]
        projected = used_chars + len(candidate) + 2
        if selected and projected > max_chars:
            continue
        selected.append(candidate)
        used_chars = projected
        if len(selected) >= max_sections:
            break
    if not selected:
        fallback = _fallback_summary(normalized, max_chars=max_chars)
        return fallback
    rendered = "\n\n".join(selected).strip()
    if len(rendered) > max_chars:
        rendered = rendered[: max_chars - 3].rstrip() + "..."
    return rendered


def extract_relevant_snippets(text: str, query: str, max_chars: int = 1600, max_snippets: int = 3) -> list[str]:
    normalized_query = repair_text_encoding(query).lower()
    query_tokens = {token for token in re.findall(r"[\u4e00-\u9fff]{2,}|[a-z0-9_-]{2,}", normalized_query) if token}
    blocks = _extract_summary_blocks(repair_text_encoding(text))
    ranked: list[tuple[float, str]] = []
    for block in blocks:
        haystack = block["content"].lower()
        overlap = sum(1 for token in query_tokens if token in haystack)
        score = block["score"] + overlap * 3
        if overlap or block["score"] >= 2:
            ranked.append((score, block["content"]))
    ranked.sort(key=lambda item: item[0], reverse=True)
    selected: list[str] = []
    used_chars = 0
    for _, content in ranked:
        if content in selected:
            continue
        projected = used_chars + len(content) + 2
        if selected and projected > max_chars:
            continue
        selected.append(content)
        used_chars = projected
        if len(selected) >= max_snippets:
            break
    return selected


def prepare_reference_documents(
    project_root: Path,
    ref_files: list[Path],
    *,
    inline_threshold_tokens: int,
    summary_max_chars: int,
) -> list[dict[str, str | int]]:
    prepared: list[dict[str, str | int]] = []
    for raw_path in ref_files:
        resolved = raw_path if raw_path.is_absolute() else (project_root / raw_path)
        resolved = resolved.resolve()
        if project_root not in resolved.parents and resolved != project_root:
            raise ValueError(f"Reference file must stay within project root: {raw_path}")
        if not resolved.exists() or not resolved.is_file():
            raise ValueError(f"Reference file not found: {raw_path}")
        content = repair_text_encoding(resolved.read_text(encoding="utf-8"))
        estimated = estimate_tokens(content)
        mode = "full"
        payload = content
        if estimated > inline_threshold_tokens:
            mode = "summary"
            payload = summarize_text(content, max_chars=summary_max_chars)
        prepared.append(
            {
                "path": str(resolved.relative_to(project_root)),
                "name": resolved.name,
                "mode": mode,
                "estimated_tokens": estimated,
                "content": payload,
            }
        )
    return prepared


def _extract_summary_blocks(text: str) -> list[dict[str, str | int]]:
    lines = [line.rstrip() for line in text.splitlines()]
    blocks: list[dict[str, str | int]] = []
    current_heading = ""
    current_body: list[str] = []
    order = 0
    for line in lines:
        stripped = line.strip()
        if re.match(r"^#{1,6}\s+", stripped):
            _append_block(blocks, current_heading, current_body, order)
            order += 1
            current_heading = re.sub(r"^#{1,6}\s+", "", stripped)
            current_body = []
            continue
        current_body.append(line)
    _append_block(blocks, current_heading, current_body, order)
    if blocks:
        return blocks

    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]
    for index, paragraph in enumerate(paragraphs):
        blocks.append(
            {
                "order": index,
                "score": _score_block("", paragraph),
                "content": _truncate_block(paragraph),
            }
        )
    return blocks


def _append_block(blocks: list[dict[str, str | int]], heading: str, body_lines: list[str], order: int) -> None:
    body = "\n".join(body_lines).strip()
    candidate = _render_block(heading, body)
    if not candidate:
        return
    score = _score_block(heading, body)
    blocks.append({"order": order, "score": score, "content": candidate})


def _render_block(heading: str, body: str) -> str:
    normalized_heading = repair_text_encoding(heading).strip()
    normalized_body = repair_text_encoding(body).strip()
    if _is_noise_block(normalized_heading, normalized_body):
        return ""
    if normalized_heading and normalized_body:
        return f"## {normalized_heading}\n{_truncate_block(normalized_body)}"
    if normalized_heading:
        return f"## {normalized_heading}"
    return _truncate_block(normalized_body)


def _score_block(heading: str, body: str) -> int:
    text = f"{heading}\n{body}".lower()
    score = 0
    for keyword in SUMMARY_KEYWORDS:
        if keyword in text:
            score += 2
    if heading:
        score += 1
    if len(body) > 80:
        score += 1
    if any(keyword in text for keyword in NOISE_KEYWORDS):
        score -= 4
    if re.search(r"!\[[^\]]*\]\([^)]+\)", body):
        score -= 1
    if body.count("|") > 12:
        score -= 2
    return score


def _is_noise_block(heading: str, body: str) -> bool:
    text = f"{heading}\n{body}".lower()
    if any(keyword in text for keyword in NOISE_KEYWORDS):
        return True
    if body.count("|") > 20:
        return True
    if re.fullmatch(r"[-|:\s]+", body):
        return True
    if len(body) < 24 and not heading:
        return True
    return False


def _truncate_block(text: str, limit: int = 480) -> str:
    compact = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(compact) <= limit:
        return compact
    return compact[: limit - 3].rstrip() + "..."


def _fallback_summary(text: str, max_chars: int) -> str:
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]
    selected: list[str] = []
    used_chars = 0
    for paragraph in paragraphs:
        if _is_noise_block("", paragraph):
            continue
        candidate = _truncate_block(paragraph, limit=360)
        projected = used_chars + len(candidate) + 2
        if selected and projected > max_chars:
            break
        selected.append(candidate)
        used_chars = projected
        if len(selected) >= 4:
            break
    if not selected:
        compact = text[:max_chars].rstrip()
        return compact + ("..." if len(text) > max_chars else "")
    return "\n\n".join(selected)
