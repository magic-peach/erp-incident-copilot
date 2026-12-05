"""Settings read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    """Runtime configuration. Every field can be overridden by an env var."""

    data_dir: Path
    runtime_dir: Path
    llm_provider: str
    router_bin: str
    router_config: str
    router_task_type: str
    direct_api: str
    direct_model: str
    max_tokens: int
    timeout_s: float
    temperature: float
    diagnose_attempts: int
    fix_attempts: int
    evidence_top_k: int
    cors_origins: tuple[str, ...]

    @property
    def landscape_source(self) -> Path:
        """The pristine landscape shipped in data/. Never modified."""
        return self.data_dir / "landscape"

    @property
    def landscape_runtime(self) -> Path:
        """The working copy that approved fixes are applied to."""
        return self.runtime_dir / "landscape"

    @property
    def tickets_dir(self) -> Path:
        return self.data_dir / "tickets"

    @property
    def db_path(self) -> Path:
        return self.runtime_dir / "copilot.db"


def load_settings() -> Settings:
    """Build settings from the environment, with defaults for local development."""
    env = os.environ.get
    return Settings(
        data_dir=Path(env("DATA_DIR", str(REPO_ROOT / "data"))),
        runtime_dir=Path(env("RUNTIME_DIR", str(REPO_ROOT / "runtime"))),
        llm_provider=env("LLM_PROVIDER", "mock"),
        router_bin=env("ROUTER_BIN", ""),
        router_config=env("ROUTER_CONFIG", ""),
        router_task_type=env("ROUTER_TASK_TYPE", "default"),
        direct_api=env("DIRECT_API", "anthropic"),
        direct_model=env("DIRECT_MODEL", ""),
        max_tokens=int(env("LLM_MAX_TOKENS", "1500")),
        timeout_s=float(env("LLM_TIMEOUT_S", "300")),
        temperature=float(env("LLM_TEMPERATURE", "0")),
        diagnose_attempts=int(env("DIAGNOSE_ATTEMPTS", "2")),
        fix_attempts=int(env("FIX_ATTEMPTS", "3")),
        evidence_top_k=int(env("EVIDENCE_TOP_K", "40")),
        cors_origins=tuple(
            o.strip() for o in env("CORS_ORIGINS", "http://localhost:3000").split(",") if o.strip()
        ),
    )
