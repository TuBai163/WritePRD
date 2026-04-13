from __future__ import annotations

from dataclasses import dataclass
from html import unescape
from html.parser import HTMLParser
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from writeprd.config import ConfigBundle
from writeprd.llm import LLMGateway
from writeprd.models import OpenQuestion, ResearchFinding, ResearchFindingLLMOutput, ResearchQuery, TaskState, WorkflowStage
from writeprd.prompting import PromptManager
from writeprd.utils import repair_text_encoding


class ResearchError(RuntimeError):
    pass


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str
    source_tier: str


class SearchProvider:
    def search(self, query: str, max_results: int) -> list[SearchResult]:
        raise NotImplementedError


class _DuckDuckGoHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.results: list[dict[str, str]] = []
        self._current: dict[str, str] | None = None
        self._capture_title = False
        self._capture_snippet = False
        self._buffer: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {key: value or "" for key, value in attrs}
        classes = set(attr_map.get("class", "").split())
        if tag == "a" and "result__a" in classes:
            href = attr_map.get("href", "")
            self._current = {"href": href, "title": "", "snippet": ""}
            self._capture_title = True
            self._buffer = []
            return
        if self._current and tag in {"a", "div"} and ("result__snippet" in classes or "result__extras__url" in classes):
            self._capture_snippet = "result__snippet" in classes
            self._buffer = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._capture_title and self._current is not None:
            self._current["title"] = self._flush_buffer()
            self._capture_title = False
            if self._current["title"] and self._current["href"]:
                self.results.append(self._current)
                self._current = None
            return
        if self._capture_snippet and tag in {"a", "div"} and self.results:
            self.results[-1]["snippet"] = self._flush_buffer()
            self._capture_snippet = False

    def handle_data(self, data: str) -> None:
        if self._capture_title or self._capture_snippet:
            self._buffer.append(data)

    def _flush_buffer(self) -> str:
        return repair_text_encoding(unescape(" ".join(part.strip() for part in self._buffer if part.strip())))


class DuckDuckGoSearchProvider(SearchProvider):
    SEARCH_URL = "https://duckduckgo.com/html/"

    def __init__(self, timeout_s: int = 20) -> None:
        self.client = httpx.Client(
            timeout=timeout_s,
            follow_redirects=True,
            headers={"User-Agent": "writeprd-research/0.1"},
        )

    def search(self, query: str, max_results: int) -> list[SearchResult]:
        response = self.client.get(self.SEARCH_URL, params={"q": query})
        response.raise_for_status()
        parser = _DuckDuckGoHTMLParser()
        parser.feed(response.text)
        results: list[SearchResult] = []
        for item in parser.results:
            resolved = self._resolve_url(item.get("href", ""))
            if not resolved:
                continue
            results.append(
                SearchResult(
                    title=item.get("title", ""),
                    url=resolved,
                    snippet=item.get("snippet", ""),
                    source_tier="TIER_3",
                )
            )
            if len(results) >= max_results:
                break
        return results

    def _resolve_url(self, raw_url: str) -> str:
        if not raw_url:
            return ""
        parsed = urlparse(raw_url)
        if "duckduckgo.com" in parsed.netloc:
            params = parse_qs(parsed.query)
            target = params.get("uddg", [""])[0]
            return unquote(target) if target else ""
        return raw_url


class ResearchEngine:
    TIER_1_HOSTS = {
        "arxiv.org",
        "dl.acm.org",
        "doi.org",
        "docs.rs",
        "github.com",
        "gitlab.com",
        "ieeexplore.ieee.org",
        "ietf.org",
        "npmjs.com",
        "pypi.org",
        "readthedocs.io",
        "w3.org",
    }
    TIER_2_HOST_HINTS = ("blog", "engineering", "dev", "developer", "medium.com", "substack.com")
    RESEARCHABLE_KEYWORDS = {
        "api",
        "architecture",
        "bluetooth",
        "ccpa",
        "chip",
        "compliance",
        "database",
        "embedding",
        "framework",
        "gdpr",
        "gemini",
        "latency",
        "memory",
        "model",
        "performance",
        "prompt",
        "protocol",
        "sdk",
        "security",
        "silero",
        "vad",
        "webrtc",
        "wifi",
        "wi-fi",
        "算法",
        "架构",
        "模型",
        "标准",
        "法规",
        "协议",
        "芯片",
        "蓝牙",
        "选型",
        "隐私",
        "安全",
        "功耗",
        "方案",
        "技术",
        "数据库",
        "合规",
        "电源",
        "提示词",
        "检索",
        "存储",
    }
    USER_DECISION_KEYWORDS = {
        "预算",
        "定价",
        "目标市场",
        "商业模式",
        "品牌",
        "续航门槛",
        "mvp范围",
        "是否必须",
        "是否需要支持",
        "目标用户",
    }

    def __init__(
        self,
        config: ConfigBundle,
        prompts: PromptManager,
        llm: LLMGateway,
        provider: SearchProvider | None = None,
    ) -> None:
        self.config = config
        self.prompts = prompts
        self.llm = llm
        self.provider = provider or DuckDuckGoSearchProvider(timeout_s=min(config.model.timeout_s, 20))

    def research(
        self,
        state: TaskState,
        stage: WorkflowStage,
        source: str,
        questions: list[OpenQuestion],
        task_dir: Path | None = None,
    ) -> list[ResearchFinding]:
        queries = self._select_queries(stage, source, questions)
        findings: list[ResearchFinding] = []
        for index, item in enumerate(queries, start=1):
            results = self.provider.search(item.query, self.config.app.research_max_sources_per_query * 3)
            curated = self._curate_results(results)[: self.config.app.research_max_sources_per_query]
            if not curated:
                continue
            prompt, _ = self.prompts.render(
                "research_findings.system.md",
                query_json=json.dumps(item.model_dump(mode="json"), ensure_ascii=False, indent=2),
                sources_json=json.dumps(
                    [
                        {
                            "title": result.title,
                            "url": result.url,
                            "snippet": result.snippet,
                            "source_tier": result.source_tier,
                        }
                        for result in curated
                    ],
                    ensure_ascii=False,
                    indent=2,
                ),
            )
            trace_dir = None
            if task_dir is not None:
                trace_dir = task_dir / "llm_traces" / f"{stage.value}_research_{source}_{index}"
            raw = self.llm.generate_structured(prompt, ResearchFindingLLMOutput, trace_dir=trace_dir, max_tokens=1600)
            finding = ResearchFinding(
                stage=stage.value,
                source=source,
                query=item.query,
                question=item.question,
                recommendation=raw.recommendation,
                alternatives=raw.alternatives,
                reasoning_summary=raw.reasoning_summary,
                citations=[citation for citation in raw.citations if self._citation_allowed(citation.url)],
            )
            if self.config.app.research_require_citations and not finding.citations:
                continue
            finding.source_tier = self._best_source_tier([citation.source_tier for citation in finding.citations])
            findings.append(finding)
        return findings

    def _select_queries(self, stage: WorkflowStage, source: str, questions: list[OpenQuestion]) -> list[ResearchQuery]:
        selected: list[ResearchQuery] = []
        for item in questions:
            if not self.is_researchable_question(item.question):
                continue
            selected.append(
                ResearchQuery(
                    stage=stage.value,
                    source=source,
                    query=item.question,
                    question=item.question,
                )
            )
            if len(selected) >= self.config.app.research_max_queries_per_stage:
                break
        return selected

    def is_researchable_question(self, text: str) -> bool:
        normalized = repair_text_encoding(text).lower()
        if not normalized.strip():
            return False
        if any(marker in normalized for marker in self.USER_DECISION_KEYWORDS):
            return False
        return any(marker in normalized for marker in self.RESEARCHABLE_KEYWORDS)

    def _curate_results(self, results: list[SearchResult]) -> list[SearchResult]:
        curated: list[SearchResult] = []
        for item in results:
            tier = self._classify_source_tier(item.url)
            if not self._tier_allowed(tier):
                continue
            curated.append(
                SearchResult(
                    title=item.title,
                    url=item.url,
                    snippet=item.snippet,
                    source_tier=tier,
                )
            )
        curated.sort(key=lambda item: (item.source_tier, item.title))
        return curated

    def _citation_allowed(self, url: str) -> bool:
        return self._tier_allowed(self._classify_source_tier(url))

    def _tier_allowed(self, tier: str) -> bool:
        policy = self.config.app.research_source_policy
        if policy == "open_web":
            return True
        if policy == "official_only":
            return tier == "TIER_1"
        return tier in {"TIER_1", "TIER_2"}

    def _classify_source_tier(self, url: str) -> str:
        host = urlparse(url).netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        if host in self.TIER_1_HOSTS:
            return "TIER_1"
        if any(host.startswith(prefix) for prefix in ("docs.", "developer.", "support.", "help.", "api.", "learn.")):
            return "TIER_1"
        if any(token in host for token in self.TIER_2_HOST_HINTS):
            return "TIER_2"
        if any(token in host for token in ("stackoverflow.com", "reddit.com", "zhihu.com", "csdn.net", "juejin.cn")):
            return "TIER_3"
        return "TIER_2"

    def _best_source_tier(self, tiers: list[str]) -> str:
        if "TIER_1" in tiers:
            return "TIER_1"
        if "TIER_2" in tiers:
            return "TIER_2"
        return "TIER_3"
