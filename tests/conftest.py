from __future__ import annotations

import shutil
import uuid
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
CREATED_TEST_DIRS: list[Path] = []


def make_test_root(name: str) -> Path:
    path = REPO_ROOT / "runs" / f"test_{name}_{uuid.uuid4().hex[:8]}"
    path.mkdir(parents=True, exist_ok=True)
    CREATED_TEST_DIRS.append(path)
    return path


def make_root(base: Path) -> Path:
    for name in ["config", "prompts", "templates"]:
        shutil.copytree(REPO_ROOT / name, base / name)
    (base / "runs").mkdir(exist_ok=True)
    (base / "memory").mkdir(exist_ok=True)
    return base


@pytest.fixture(autouse=True)
def cleanup_test_run_dirs():
    yield
    while CREATED_TEST_DIRS:
        path = CREATED_TEST_DIRS.pop()
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
