"""Model providers: the MCP inference router, a direct API call, and a mock.

All three take a ``Prompt`` and return a ``Completion``. A ``Prompt`` carries the
text sent to a real model plus a structured ``context`` that only the
``MockProvider`` reads.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any, ClassVar, Literal, TextIO

import httpx

from app.config import Settings

Purpose = Literal["plan", "diagnose", "fix"]

# Environment variables the router subprocess may need. The MCP SDK gives a stdio
# server an allow-listed environment, so these are passed through explicitly.
ROUTER_ENV_PASSTHROUGH = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GROQ_API_KEY",
    "ROUTER_CONFIG",
    "RUST_LOG",
)


class ProviderError(RuntimeError):
    """A provider could not produce a completion."""


@dataclass
class Prompt:
    """What to send. ``schema`` is the JSON schema of the expected reply (used where the
    provider can enforce it); ``context`` is read only by the ``MockProvider``."""

    purpose: Purpose
    text: str
    context: dict[str, Any] = field(default_factory=dict)
    schema: dict[str, Any] | None = None


def estimate_tokens(text: str) -> int:
    """Rough token count (about 4 characters per token) for providers that don't report usage."""
    return max(1, (len(text) + 3) // 4)


@dataclass
class Completion:
    text: str
    provider: str
    backend: str
    model: str
    latency_ms: float
    failovers: int = 0
    cached: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    tokens_estimated: bool = True
    cost_usd: float | None = None

    @classmethod
    def with_estimate(cls, prompt: Prompt, text: str, **kw: Any) -> Completion:
        """A completion whose token counts are estimated from the texts."""
        return cls(
            text=text,
            prompt_tokens=estimate_tokens(prompt.text),
            completion_tokens=estimate_tokens(text),
            tokens_estimated=True,
            **kw,
        )


class Provider:
    """Base class. Providers are async context managers so a router session can
    stay open for a whole investigation; the default enter/exit do nothing."""

    name = "base"

    async def __aenter__(self) -> Provider:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None

    async def complete(self, prompt: Prompt) -> Completion:
        raise NotImplementedError


# --------------------------------------------------------------------------- router


class RouterProvider(Provider):
    """Calls ``route_completion`` on the mcp-inference-router over stdio."""

    name = "router"

    def __init__(self, settings: Settings) -> None:
        if not settings.router_bin or not Path(settings.router_bin).is_file():
            raise ProviderError(f"ROUTER_BIN is not an executable file: {settings.router_bin!r}")
        self._settings = settings
        self._stack: AsyncExitStack | None = None
        self._client: Any = None

    async def __aenter__(self) -> RouterProvider:
        from mcp import Client, StdioServerParameters, stdio_client

        s = self._settings
        s.runtime_dir.mkdir(parents=True, exist_ok=True)
        args = ["--config", s.router_config] if s.router_config else []
        env = {k: v for k in ROUTER_ENV_PASSTHROUGH if (v := os.environ.get(k))}
        params = StdioServerParameters(
            command=s.router_bin, args=args, env=env, cwd=str(s.runtime_dir)
        )
        self._stack = AsyncExitStack()
        errlog: TextIO = self._stack.enter_context((s.runtime_dir / "router.log").open("a"))
        transport = stdio_client(params, errlog=errlog)
        self._client = await self._stack.enter_async_context(Client(transport, mode="legacy"))
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._stack is not None:
            await self._stack.aclose()
        self._stack = None
        self._client = None

    async def complete(self, prompt: Prompt) -> Completion:
        if self._client is None:
            raise ProviderError("RouterProvider used outside 'async with'")
        from mcp import MCPError

        try:
            result = await self._client.call_tool(
                "route_completion",
                {
                    "prompt": prompt.text,
                    "task_type": self._settings.router_task_type,
                    "max_tokens": self._settings.max_tokens,
                },
                read_timeout_seconds=self._settings.timeout_s,
            )
        except MCPError as exc:
            raise ProviderError(f"router call failed: {exc}") from exc
        texts = [c.text for c in result.content if getattr(c, "type", "") == "text"]
        if result.is_error:
            raise ProviderError(f"router error: {' '.join(texts)}")
        data = result.structured_content or json.loads(texts[0])
        reported = "input_tokens" in data and "output_tokens" in data
        return Completion(
            text=data["response"],
            provider=self.name,
            backend=data["backend"],
            model=data["model"],
            latency_ms=float(data["latency_ms"]),
            failovers=int(data.get("failovers", 0)),
            cached=bool(data.get("cached", False)),
            prompt_tokens=int(data["input_tokens"]) if reported else estimate_tokens(prompt.text),
            completion_tokens=(
                int(data["output_tokens"]) if reported else estimate_tokens(data["response"])
            ),
            tokens_estimated=not reported,
            cost_usd=float(data["cost_usd"]) if "cost_usd" in data else None,
        )


# --------------------------------------------------------------------------- direct


class DirectProvider(Provider):
    """Calls the Anthropic Messages API or the OpenAI Chat Completions API directly."""

    name = "direct"
    DEFAULT_MODELS: ClassVar[dict[str, str]] = {
        "anthropic": "claude-sonnet-5-5",
        "openai": "gpt-5-mini",
    }

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        if settings.direct_api not in self.DEFAULT_MODELS:
            raise ProviderError("DIRECT_API must be 'anthropic' or 'openai'")
        key_var = "ANTHROPIC_API_KEY" if settings.direct_api == "anthropic" else "OPENAI_API_KEY"
        key = os.environ.get(key_var)
        if not key:
            raise ProviderError(f"{key_var} is not set")
        self._api = settings.direct_api
        self._key = key
        self._model = settings.direct_model or self.DEFAULT_MODELS[self._api]
        self._max_tokens = settings.max_tokens
        self._http = client or httpx.AsyncClient(timeout=settings.timeout_s)

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self._http.aclose()

    async def complete(self, prompt: Prompt) -> Completion:
        try:
            return await self._complete(prompt)
        except (httpx.HTTPError, KeyError, IndexError) as exc:
            raise ProviderError(f"{self._api} call failed: {exc}") from exc

    async def _complete(self, prompt: Prompt) -> Completion:
        start = time.perf_counter()
        if self._api == "anthropic":
            resp = await self._http.post(
                "https://api.anthropic.com/v1/messages",
                headers={"x-api-key": self._key, "anthropic-version": "2023-06-01"},
                json={
                    "model": self._model,
                    "max_tokens": self._max_tokens,
                    "messages": [{"role": "user", "content": prompt.text}],
                },
            )
            resp.raise_for_status()
            text = "".join(b.get("text", "") for b in resp.json()["content"])
        else:
            resp = await self._http.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"authorization": f"Bearer {self._key}"},
                json={
                    "model": self._model,
                    "max_completion_tokens": self._max_tokens,
                    "messages": [{"role": "user", "content": prompt.text}],
                },
            )
            resp.raise_for_status()
            text = resp.json()["choices"][0]["message"]["content"] or ""
        return Completion(
            text=text,
            provider=self.name,
            backend=self._api,
            model=self._model,
            latency_ms=(time.perf_counter() - start) * 1000,
        )


# --------------------------------------------------------------------------- mock

Responder = Callable[[Prompt], str]


class MockProvider(Provider):
    """Deterministic provider for tests and CI.

    By default it answers with the rule-based policy in ``heuristics.py``. Tests
    can pass ``scripted``: a list of raw responses (or callables) returned in order,
    to exercise retries and validation failures.
    """

    name = "mock"

    def __init__(self, scripted: list[str | Responder] | None = None) -> None:
        self._scripted = list(scripted) if scripted is not None else None
        self.prompts: list[Prompt] = []

    async def complete(self, prompt: Prompt) -> Completion:
        from app.agent import heuristics

        self.prompts.append(prompt)
        if self._scripted is not None:
            if not self._scripted:
                raise ProviderError("MockProvider ran out of scripted responses")
            item = self._scripted.pop(0)
            text = item(prompt) if callable(item) else item
        elif prompt.purpose == "plan":
            text = json.dumps(heuristics.plan(prompt.context))
        elif prompt.purpose == "diagnose":
            answer = heuristics.diagnose(prompt.context)
            answer.pop("proposed_fix", None)
            text = json.dumps(answer)
        else:
            text = json.dumps(heuristics.fix(prompt.context))
        return Completion.with_estimate(
            prompt, text, provider=self.name, backend="mock", model="rules-v1", latency_ms=0.0
        )


def make_provider(settings: Settings) -> Provider:
    """Build the provider named by ``LLM_PROVIDER``.

    ``router`` falls back to ``DirectProvider`` when the router binary is missing
    and an API key for ``DIRECT_API`` is set.
    """
    if settings.llm_provider == "router":
        try:
            return RouterProvider(settings)
        except ProviderError as router_error:
            try:
                return DirectProvider(settings)
            except ProviderError as direct_error:
                raise ProviderError(f"{router_error}; no direct fallback: {direct_error}") from None
    if settings.llm_provider == "direct":
        return DirectProvider(settings)
    if settings.llm_provider == "mock":
        return MockProvider()
    raise ProviderError(
        f"LLM_PROVIDER must be router, direct or mock, not {settings.llm_provider!r}"
    )
