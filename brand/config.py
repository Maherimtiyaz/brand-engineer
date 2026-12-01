"""Settings and .env loading.

The .env file is loaded by absolute path (the backend folder), so commands work
no matter which directory you run them from. Variables already set in the shell
win over .env values.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parents[1]
PACKAGE_DIR = Path(__file__).resolve().parent
PROMPTS_DIR = PACKAGE_DIR / "generate" / "prompts"

load_dotenv(BACKEND_DIR / ".env", override=False)


def _env(*names: str, default: str | None = None) -> str | None:
    """Return the first non-empty environment variable among `names`."""
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    return default


@dataclass(frozen=True)
class LLMConfig:
    role: str
    model: str | None
    base_url: str | None
    api_key: str | None
    temperature: float
    timeout: float = 600.0  # seconds per request
    max_tokens: int = 2048  # hard cap on output length

    @property
    def configured(self) -> bool:
        return bool(self.model)

    def describe(self) -> str:
        if not self.configured:
            return f"{self.role}: not configured"
        return f"{self.role}: {self.model} @ {self.base_url or 'default OpenAI endpoint'}"


def llm_config(role: str) -> LLMConfig:
    """Config for a model role ("cheap" or "strong").

    LLM_CHEAP_* / LLM_STRONG_* override the shared LLM_* variables, so an
    existing single-model .env keeps working unchanged.
    """
    prefix = f"LLM_{role.upper()}_"
    default_temp = "0.2" if role == "cheap" else "0.7"
    return LLMConfig(
        role=role,
        model=_env(prefix + "MODEL", "LLM_MODEL"),
        base_url=_env(prefix + "BASE_URL", "LLM_BASE_URL"),
        api_key=_env(prefix + "API_KEY", "LLM_API_KEY", default="not-needed"),
        temperature=float(_env(prefix + "TEMPERATURE", default=default_temp)),
        timeout=float(_env(prefix + "TIMEOUT", "LLM_TIMEOUT", default="600")),
        max_tokens=int(_env(prefix + "MAX_TOKENS", "LLM_MAX_TOKENS", default="2048")),
    )


@dataclass(frozen=True)
class Settings:
    data_dir: Path

    @property
    def db_path(self) -> Path:
        return self.data_dir / "brand.db"

    @property
    def notes_dir(self) -> Path:
        return self.data_dir / "notes"

    @property
    def profile_path(self) -> Path:
        return self.data_dir / "profile.yaml"

    @property
    def report_path(self) -> Path:
        return self.data_dir / "strategy_report.json"

    @property
    def imports_dir(self) -> Path:
        return self.data_dir / "imports"


def get_settings() -> Settings:
    data_dir = Path(_env("BRAND_DATA_DIR", default=str(BACKEND_DIR / "data"))).expanduser()
    return Settings(data_dir=data_dir.resolve())


def x_bearer_token() -> str | None:
    return _env("X_BEARER_TOKEN")
