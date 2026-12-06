"""Settings read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _on(value: str) -> bool:
    return value.strip().lower() in ("1", "on", "true", "yes")


@dataclass(frozen=True)
class Features:
    """Accuracy features, each behind its own flag so its effect can be measured alone.

    All default to off; eval/ablation.py measures them before any default changes.
    """

    tool_hints: bool = False  # TOOL_HINTS: no-match lookups name near misses (notes only)
    hybrid: bool = False  # HYBRID: rule candidates are shown to the model to confirm or reject
    votes: int = 1  # VOTES: diagnosis samples; a majority is needed, else escalate
    vote_temperature: float = 0.7  # VOTE_TEMPERATURE
    vote_discount: float = 0.85  # VOTE_DISCOUNT: confidence factor when agreement isn't unanimous
    verifier: bool = False  # VERIFIER: a call that can reject a dry-run-valid fix
    # MEMORY: similar approved (or rolled-back) past fixes are shown as citable records.
    # A past fix can support a diagnosis, never replace current evidence.
    memory: bool = False

    def label(self) -> str:
        on = [
            n
            for n, v in (
                ("hints", self.tool_hints),
                ("hybrid", self.hybrid),
                (f"votes{self.votes}", self.votes > 1),
                ("verifier", self.verifier),
                ("memory", self.memory),
            )
            if v
        ]
        return "+".join(on) or "baseline"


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
    direct_base_url: str
    direct_api_key_env: str
    max_tokens: int
    timeout_s: float
    temperature: float
    seed: int | None
    rate_limit_retries: int
    diagnose_attempts: int
    fix_attempts: int
    evidence_top_k: int
    ollama_num_ctx: int | None
    gemini_model: str
    gemini_rpm: int
    gemini_rpd: int
    features: Features
    cors_origins: tuple[str, ...]
    # Product features (phase 4). They don't change a diagnosis; all default to off.
    blast_radius: bool = False  # BLAST_RADIUS: impact and risk shown before approval
    auditor: bool = False  # AUDITOR: ticketless config audit (API and make audit)
    intake: bool = False  # INTAKE: email (and optionally Slack) tickets
    console_url: str = "http://localhost:3000"  # links in intake replies
    support_address: str = "support@demo.local"  # INTAKE_ADDRESS
    intake_inbox: Path | None = None  # INTAKE_INBOX: folder of .eml files to read
    intake_outbox: Path | None = None  # INTAKE_OUTBOX: replies written here when no SMTP
    smtp_host: str = ""  # SMTP_HOST: send replies through this server (e.g. Mailpit)
    smtp_port: int = 1025  # SMTP_PORT
    mailpit_api: str = ""  # MAILPIT_API: read inbound mail from Mailpit's REST API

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
        direct_base_url=env("DIRECT_BASE_URL", ""),
        direct_api_key_env=env("DIRECT_API_KEY_ENV", ""),
        max_tokens=int(env("LLM_MAX_TOKENS", "1500")),
        timeout_s=float(env("LLM_TIMEOUT_S", "300")),
        temperature=float(env("LLM_TEMPERATURE", "0")),
        seed=int(seed) if (seed := env("LLM_SEED", "")) else None,
        rate_limit_retries=int(env("LLM_RATE_LIMIT_RETRIES", "5")),
        diagnose_attempts=int(env("DIAGNOSE_ATTEMPTS", "2")),
        fix_attempts=int(env("FIX_ATTEMPTS", "3")),
        evidence_top_k=int(env("EVIDENCE_TOP_K", "40")),
        # 0 sends no num_ctx (Ollama's default, 4096 for the models used here).
        ollama_num_ctx=int(env("OLLAMA_NUM_CTX", "8192")) or None,
        gemini_model=env("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        gemini_rpm=int(env("GEMINI_RPM", "15")),
        gemini_rpd=int(env("GEMINI_RPD", "500")),
        features=Features(
            tool_hints=_on(env("TOOL_HINTS", "off")),
            hybrid=_on(env("HYBRID", "off")),
            votes=max(1, int(env("VOTES", "1"))),
            vote_temperature=float(env("VOTE_TEMPERATURE", "0.7")),
            vote_discount=float(env("VOTE_DISCOUNT", "0.85")),
            verifier=_on(env("VERIFIER", "off")),
            memory=_on(env("MEMORY", "off")),
        ),
        cors_origins=tuple(
            o.strip() for o in env("CORS_ORIGINS", "http://localhost:3000").split(",") if o.strip()
        ),
        blast_radius=_on(env("BLAST_RADIUS", "off")),
        auditor=_on(env("AUDITOR", "off")),
        intake=_on(env("INTAKE", "off")),
        console_url=env("CONSOLE_URL", "http://localhost:3000").rstrip("/"),
        support_address=env("INTAKE_ADDRESS", "support@demo.local"),
        intake_inbox=Path(v) if (v := env("INTAKE_INBOX", "")) else None,
        intake_outbox=Path(v) if (v := env("INTAKE_OUTBOX", "")) else None,
        smtp_host=env("SMTP_HOST", ""),
        smtp_port=int(env("SMTP_PORT", "1025")),
        mailpit_api=env("MAILPIT_API", "").rstrip("/"),
    )
