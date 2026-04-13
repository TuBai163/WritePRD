from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
from pydantic import BaseModel

from writeprd.config import ConfigBundle, ConfigError
from writeprd.normalization import normalize_structured_output
from writeprd.utils import extract_json_block, repair_text_encoding


class LLMError(RuntimeError):
    pass


class LLMTruncatedError(LLMError):
    pass


class LLMGateway:
    def __init__(self, config: ConfigBundle) -> None:
        self.config = config
        self.client = httpx.Client(timeout=self.config.model.timeout_s)

    def _endpoint(self) -> str:
        return self.config.model.base_url.rstrip("/") + "/v1/chat/completions"

    def generate_structured(
        self,
        system_prompt: str,
        schema: type[BaseModel],
        trace_dir: Path | None = None,
        max_tokens: int | None = None,
    ) -> BaseModel:
        payload = {
            "model": self.config.model.model,
            "temperature": self.config.model.temperature,
            "max_tokens": max_tokens or self.config.model.max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": "只返回 JSON 对象，不要解释。"},
            ],
        }
        try:
            api_key = self.config.model_api_key()
        except ConfigError as exc:
            raise LLMError(str(exc)) from exc

        self._write_trace_request(trace_dir, payload, system_prompt)
        last_error: Exception | None = None
        for attempt in range(self.config.model.max_retries + 1):
            try:
                response = self.client.post(
                    self._endpoint(),
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json=payload,
                )
                response.raise_for_status()
                body = response.json()
                choice = body["choices"][0]
                raw = repair_text_encoding(choice["message"]["content"])
                self._write_trace_response(trace_dir, raw, body, attempt)

                finish_reason = str(choice.get("finish_reason") or "").lower()
                native_finish_reason = str(choice.get("native_finish_reason") or "").lower()
                if finish_reason == "length" or native_finish_reason == "max_tokens":
                    raise LLMTruncatedError("response truncated by max_tokens")

                data = extract_json_block(raw)
                self._write_trace_parsed(trace_dir, data)
                normalized, notes = normalize_structured_output(schema, data)
                self._write_trace_normalized(trace_dir, normalized, notes)
                return schema.model_validate(normalized)
            except Exception as exc:
                last_error = exc
                self._write_trace_error(trace_dir, exc, attempt)
                if isinstance(exc, LLMTruncatedError):
                    break
                if isinstance(exc, httpx.HTTPStatusError) and 400 <= exc.response.status_code < 500:
                    break
                if attempt < self.config.model.max_retries:
                    time.sleep(2**attempt)
        if isinstance(last_error, LLMTruncatedError):
            raise last_error
        raise LLMError(f"LLM request failed: {last_error}") from last_error

    def _write_trace_request(self, trace_dir: Path | None, payload: dict, system_prompt: str) -> None:
        if trace_dir is None:
            return
        trace_dir.mkdir(parents=True, exist_ok=True)
        (trace_dir / "request.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        (trace_dir / "prompt.txt").write_text(system_prompt, encoding="utf-8")

    def _write_trace_response(self, trace_dir: Path | None, raw: str, body: dict, attempt: int) -> None:
        if trace_dir is None:
            return
        trace_dir.mkdir(parents=True, exist_ok=True)
        (trace_dir / "response.txt").write_text(raw, encoding="utf-8")
        (trace_dir / f"response_body_attempt_{attempt}.json").write_text(
            json.dumps(body, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _write_trace_parsed(self, trace_dir: Path | None, data: dict) -> None:
        if trace_dir is None:
            return
        trace_dir.mkdir(parents=True, exist_ok=True)
        (trace_dir / "parsed.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _write_trace_normalized(self, trace_dir: Path | None, data: dict, notes: list[str]) -> None:
        if trace_dir is None:
            return
        trace_dir.mkdir(parents=True, exist_ok=True)
        (trace_dir / "normalized.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        if notes:
            (trace_dir / "normalization_notes.txt").write_text("\n".join(notes), encoding="utf-8")

    def _write_trace_error(self, trace_dir: Path | None, exc: Exception, attempt: int) -> None:
        if trace_dir is None:
            return
        trace_dir.mkdir(parents=True, exist_ok=True)
        (trace_dir / f"error_attempt_{attempt}.txt").write_text(str(exc), encoding="utf-8")
