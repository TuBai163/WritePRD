from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from writeprd.config import ConfigBundle
from writeprd.utils import repair_text_encoding


class ArtifactManager:
    def __init__(self, config: ConfigBundle) -> None:
        self.config = config
        self.config.runs_dir.mkdir(parents=True, exist_ok=True)
        self.config.prds_dir.mkdir(parents=True, exist_ok=True)
        self.config.memory_dir.mkdir(parents=True, exist_ok=True)

    def task_dir(self, task_id: str) -> Path:
        return self.config.runs_dir / task_id

    def ensure_task_dir(self, task_id: str) -> Path:
        path = self.task_dir(task_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def write_text(self, path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(content, encoding="utf-8")
        try:
            temp.replace(path)
        except PermissionError:
            path.write_text(content, encoding="utf-8")
            if temp.exists():
                temp.unlink(missing_ok=True)

    def write_json(self, path: Path, payload: Any) -> None:
        data = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
        self.write_text(path, data + "\n")

    def read_text(self, path: Path, default: str = "") -> str:
        if not path.exists():
            return default
        return repair_text_encoding(path.read_text(encoding="utf-8"))

    def read_json(self, path: Path) -> dict[str, Any]:
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def append_jsonl(self, path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")

    def task_state_paths(self) -> list[Path]:
        if not self.config.runs_dir.exists():
            return []
        return sorted(
            path / "state.json"
            for path in self.config.runs_dir.iterdir()
            if path.is_dir() and (path / "state.json").exists()
        )
