"""Record model replies to a cassette file and replay them without a model.

A cassette maps a hash of (purpose, prompt text, reply schema) to the completion
that came back, or to the provider error. Replaying a cassette makes a model run
reproducible offline: CI replays the recorded legacy run and compares it with
eval/baseline.json. If the code changes a prompt, its hash is no longer in the
cassette and the replay stops with a clear "cassette miss" error; re-record then.

Cassettes store prompts and replies only: never keys, never headers.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from types import TracebackType
from typing import Any

from app.agent.providers import Completion, Prompt, Provider, ProviderError


class CassetteMiss(ProviderError):
    """The prompt isn't in the cassette: the prompts changed since it was recorded."""


def prompt_key(prompt: Prompt) -> str:
    schema = json.dumps(prompt.schema, sort_keys=True) if prompt.schema else ""
    raw = f"{prompt.purpose}\n{schema}\n{prompt.text}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _open(path: Path, mode: str) -> Any:
    return gzip.open(path, mode + "t") if path.suffix == ".gz" else path.open(mode)


def load(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"meta": {}, "entries": {}}
    with _open(path, "r") as f:
        data: dict[str, Any] = json.load(f)
    return data


def save(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _open(path, "w") as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.write("\n")


class RecordingProvider(Provider):
    """Passes calls to ``inner`` and records every reply (or error) under its prompt hash."""

    def __init__(self, inner: Provider, path: Path, meta: dict[str, Any]) -> None:
        self.inner = inner
        self.name = inner.name
        self.path = path
        self.data = load(path)
        self.data["meta"] = meta

    async def __aenter__(self) -> RecordingProvider:
        await self.inner.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.inner.__aexit__(exc_type, exc, tb)
        save(self.path, self.data)

    async def complete(self, prompt: Prompt) -> Completion:
        key = prompt_key(prompt)
        try:
            c = await self.inner.complete(prompt)
        except ProviderError as exc:
            self.data["entries"][key] = {"purpose": prompt.purpose, "error": str(exc)}
            raise
        self.data["entries"][key] = {"purpose": prompt.purpose, "completion": asdict(c)}
        return c


class CassetteProvider(Provider):
    """Replays a recorded cassette. Never calls a model."""

    name = "cassette"

    def __init__(self, path: Path) -> None:
        if not path.is_file():
            raise ProviderError(f"cassette {path} does not exist")
        self.path = path
        self.data = load(path)
        self.meta: dict[str, Any] = self.data.get("meta", {})

    async def complete(self, prompt: Prompt) -> Completion:
        entry = self.data["entries"].get(prompt_key(prompt))
        if entry is None:
            raise CassetteMiss(
                f"cassette miss for a {prompt.purpose} prompt: the prompts changed since "
                f"{self.path.name} was recorded; re-record it (see eval/README in ARCHITECTURE.md)"
            )
        if "error" in entry:
            raise ProviderError(entry["error"])
        return Completion(**entry["completion"])
