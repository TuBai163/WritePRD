from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from writeprd.models import AppConfig, FeishuConfig, ModelConfig


ENV_PREFIX = "WRITEPRD_"


class ConfigError(RuntimeError):
    pass


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"Missing config file: {path}")
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise ConfigError(f"Config file must contain a mapping: {path}")
    return data


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _coerce_env(value: str, current: Any) -> Any:
    if isinstance(current, bool):
        return value.lower() in {"1", "true", "yes", "on"}
    if isinstance(current, int):
        return int(value)
    if isinstance(current, float):
        return float(value)
    return value


def _apply_env(prefix: str, data: dict[str, Any]) -> dict[str, Any]:
    result = dict(data)
    for key, current in list(result.items()):
        env_key = f"{ENV_PREFIX}{prefix}_{key}".upper()
        if env_key in os.environ:
            result[key] = _coerce_env(os.environ[env_key], current)
    return result


class ConfigBundle:
    def __init__(self, root: Path, app: AppConfig, model: ModelConfig, feishu: FeishuConfig) -> None:
        self.root = root
        self.app = app
        self.model = model
        self.feishu = feishu

    @property
    def project_root(self) -> Path:
        configured = Path(self.app.project_root)
        if configured == Path("."):
            return self.root
        return configured if configured.is_absolute() else (self.root / configured).resolve()

    @property
    def runs_dir(self) -> Path:
        return (self.project_root / self.app.runs_dir).resolve()

    @property
    def prds_dir(self) -> Path:
        return (self.project_root / self.app.prds_dir).resolve()

    @property
    def memory_dir(self) -> Path:
        return (self.project_root / self.app.memory_dir).resolve()

    @property
    def prompts_dir(self) -> Path:
        return (self.project_root / self.app.prompts_dir).resolve()

    @property
    def templates_dir(self) -> Path:
        return (self.project_root / self.app.templates_dir).resolve()

    def model_api_key(self) -> str:
        api_key = os.getenv(self.model.api_key_env, "")
        if not api_key:
            raise ConfigError(f"Missing model API key env var: {self.model.api_key_env}")
        return api_key

    def feishu_app_secret(self) -> str:
        secret = os.getenv(self.feishu.app_secret_env, "")
        if not secret:
            raise ConfigError(f"Missing Feishu app secret env var: {self.feishu.app_secret_env}")
        return secret

    def feishu_verification_token(self) -> str:
        token = os.getenv(self.feishu.webhook_verification_token_env, "")
        if not token:
            raise ConfigError(
                f"Missing Feishu verification token env var: {self.feishu.webhook_verification_token_env}"
            )
        return token

    def feishu_encrypt_key(self) -> str:
        key = os.getenv(self.feishu.webhook_encrypt_key_env, "")
        if not key:
            raise ConfigError(f"Missing Feishu encrypt key env var: {self.feishu.webhook_encrypt_key_env}")
        return key

    def optional_feishu_encrypt_key(self) -> str | None:
        key = os.getenv(self.feishu.webhook_encrypt_key_env, "")
        return key or None


def load_config(root: Path | None = None) -> ConfigBundle:
    base = (root or Path.cwd()).resolve()
    _load_dotenv(base / ".env")
    config_dir = base / "config"
    app_data = _apply_env("APP", _load_yaml(config_dir / "app_config.yaml"))
    model_data = _apply_env("MODEL", _load_yaml(config_dir / "model_config.yaml"))
    feishu_data = _apply_env("FEISHU", _load_yaml(config_dir / "feishu_config.yaml"))
    return ConfigBundle(
        base,
        AppConfig.model_validate(app_data),
        ModelConfig.model_validate(model_data),
        FeishuConfig.model_validate(feishu_data),
    )
