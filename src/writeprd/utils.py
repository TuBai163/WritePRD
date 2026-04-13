from __future__ import annotations

import json
import random
import re
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path


_NATURAL_TEXT_MARKERS = "的是了在人和有与及需求方案设计系统用户产品数据功能可以需要输出输入确认修改补充重做，。！？：；（）"


def make_task_id(now: datetime | None = None) -> str:
    dt = now or datetime.now(timezone.utc)
    return f"task_{dt.strftime('%Y%m%d_%H%M%S')}_{random.randint(0, 9999):04d}"


def make_prd_id(now: datetime | None = None) -> str:
    dt = now or datetime.now(timezone.utc)
    return f"prd_{dt.strftime('%Y%m%d_%H%M%S')}_{random.randint(0, 9999):04d}"


def make_session_id(session_type: str, now: datetime | None = None) -> str:
    dt = now or datetime.now(timezone.utc)
    return f"session_{session_type}_{dt.strftime('%Y%m%d_%H%M%S')}_{random.randint(0, 9999):04d}"


def file_sha256(path: Path) -> str:
    digest = sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def repair_text_encoding(text: str) -> str:
    if not text:
        return text
    baseline = _natural_text_score(text)
    for codec in ("gbk", "gb18030"):
        try:
            repaired = text.encode(codec).decode("utf-8")
        except UnicodeError:
            continue
        if _natural_text_score(repaired) > baseline:
            return repaired
    return text


def is_garbled_text(text: str, threshold: float = 0.4) -> bool:
    if not text:
        return True
    cleaned = text.strip()
    if not cleaned:
        return True
    suspicious = sum(1 for char in cleaned if char in {"?", "锟", "�"})
    signal = sum(
        1
        for char in cleaned
        if ("a" <= char.lower() <= "z") or ("0" <= char <= "9") or ("\u4e00" <= char <= "\u9fff")
    )
    if signal == 0:
        return True
    return suspicious / len(cleaned) > threshold


def _natural_text_score(text: str) -> int:
    return sum(text.count(char) for char in _NATURAL_TEXT_MARKERS)


def estimate_tokens(text: str) -> int:
    """Estimate token count accounting for CJK characters (~1.5 tokens each)
    and ASCII/Latin text (~4 chars per token)."""
    if not text:
        return 0
    cjk = 0
    other = 0
    for char in text:
        if "\u4e00" <= char <= "\u9fff" or "\u3400" <= char <= "\u4dbf" or "\uf900" <= char <= "\ufaff":
            cjk += 1
        else:
            other += 1
    return max(1, int(cjk * 1.5) + other // 4)


def extract_json_block(raw: str) -> dict:
    text = repair_text_encoding(raw.strip())
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.DOTALL)
    if fenced:
        text = fenced.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("Model response does not contain a JSON object")
    candidate = text[start : end + 1]
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        sanitized = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", " ", candidate)
        return json.loads(sanitized)


def split_markdown_sections(markdown: str, heading_level: int = 2) -> list[dict[str, str]]:
    text = repair_text_encoding(markdown)
    pattern = rf"^{'#' * heading_level}\s+(.+)$"
    matches = list(re.finditer(pattern, text, flags=re.MULTILINE))
    sections: list[dict[str, str]] = []
    for index, match in enumerate(matches):
        heading = match.group(1).strip()
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        sections.append({"heading": heading, "content": text[start:end].strip()})
    return sections
