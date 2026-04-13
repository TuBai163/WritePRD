from __future__ import annotations

from jinja2 import Template

from writeprd.config import ConfigBundle
from writeprd.utils import file_sha256, repair_text_encoding


class PromptManager:
    def __init__(self, config: ConfigBundle) -> None:
        self.config = config

    def load(self, prompt_name: str) -> tuple[str, str]:
        path = self.config.prompts_dir / prompt_name
        text = repair_text_encoding(path.read_text(encoding="utf-8"))
        return text, file_sha256(path)

    def render(self, prompt_name: str, **context: str) -> tuple[str, str]:
        text, prompt_hash = self.load(prompt_name)
        return Template(text).render(**context), prompt_hash


class TemplateManager:
    def __init__(self, config: ConfigBundle) -> None:
        self.config = config

    def render(self, template_name: str, **context: object) -> str:
        path = self.config.templates_dir / template_name
        template = Template(repair_text_encoding(path.read_text(encoding="utf-8")))
        return template.render(**context).rstrip() + "\n"
