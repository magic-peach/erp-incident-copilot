"""Model providers: the MCP inference router, a direct API call, and a mock.

All three take a ``Prompt`` and return a ``Completion``. A ``Prompt`` carries the
text sent to a real model plus a structured ``context`` that only the
``MockProvider`` reads.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import TracebackType
from typing import Any, ClassVar, Literal, TextIO

import httpx

from app.config import Settings

log = logging.getLogger(__name__)

Purpose = Literal["plan", "diagnose", "fix", "verify"]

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


class DailyQuotaExhausted(ProviderError):
    """The API's per-day quota is used up: stop the run cleanly and resume another day."""


@dataclass
class Prompt:
    """What to send. ``schema`` is the JSON schema of the expected reply (used where the
    provider can enforce it); ``context`` is read only by the ``MockProvider``."""

    purpose: Purpose
    text: str
    context: dict[str, Any] = field(default_factory=dict)
    schema: dict[str, Any] | None = None
    # Per-call sampling (voting): a temperature override and the sample number, which
    # offsets the seed so samples differ even when LLM_SEED is fixed.
    temperature: float | None = None
    sample: int = 0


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
    num_ctx: int | None = None
    context_tight: bool = False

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
            raise ProviderError(f"router call failed: {_describe(exc)}") from exc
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


GEMINI_OPENAI_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
_RETRY_DELAY = re.compile(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"')


def is_daily_quota(body: str) -> bool:
    """A 429 whose quota is per day (Gemini names it, e.g. ...PerDayPerProjectPerModel...)."""
    low = body.lower()
    return "perday" in low or "per day" in low or "requests per day" in low


class RequestLimiter:
    """Client-side requests-per-minute and per-day limits (Gemini free tier).

    Waits before a request that would exceed the per-minute limit; raises
    ``DailyQuotaExhausted`` before one that would exceed the per-day limit.
    The day count lives in this process: a resumed run starts a fresh count, and the
    server's own 429 is still honoured.
    """

    def __init__(self, rpm: int, rpd: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.rpm = rpm
        self.rpd = rpd
        self.clock = clock
        self.recent: list[float] = []
        self.today = 0

    async def acquire(self) -> None:
        if self.rpd and self.today >= self.rpd:
            raise DailyQuotaExhausted(f"client-side daily limit of {self.rpd} requests reached")
        while self.rpm:
            now = self.clock()
            self.recent = [t for t in self.recent if now - t < 60.0]
            if len(self.recent) < self.rpm:
                break
            await asyncio.sleep(60.0 - (now - self.recent[0]) + 0.05)
        self.recent.append(self.clock())
        self.today += 1


_DURATION = re.compile(
    r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m(?!s))?(?:(\d+(?:\.\d+)?)s)?(?:(\d+)ms)?$"
)
MAX_RATE_LIMIT_WAIT_S = 120.0


def _seconds(value: str) -> float | None:
    """'12', '26.7s', '1m2.5s', '450ms' -> seconds."""
    value = value.strip()
    try:
        return float(value)
    except ValueError:
        pass
    m = _DURATION.match(value)
    if not m or not any(m.groups()):
        return None
    h, mi, sec, ms = (float(g) if g else 0.0 for g in m.groups())
    return h * 3600 + mi * 60 + sec + ms / 1000


def rate_limit_wait(headers: httpx.Headers, attempt: int, body: str = "") -> float:
    """How long to wait after a 429: the server's hint, else exponential backoff; capped."""
    if m := _RETRY_DELAY.search(body):
        return min(max(float(m[1]), 0.5), MAX_RATE_LIMIT_WAIT_S)
    for name in ("retry-after", "x-ratelimit-reset-tokens", "x-ratelimit-reset-requests"):
        if name in headers and (secs := _seconds(headers[name])) is not None:
            return min(max(secs, 0.5), MAX_RATE_LIMIT_WAIT_S)
    return min(2.0 * float(2**attempt), MAX_RATE_LIMIT_WAIT_S)


class DirectProvider(Provider):
    """Calls a model API directly, with the reply schema enforced where the API allows it.

    ``DIRECT_API`` picks the API:

    - ``anthropic``: Messages API. The schema is enforced as a forced tool call.
    - ``openai``: Chat Completions with ``response_format`` (``json_schema``, then
      ``json_object``, then plain text if the endpoint rejects the format).
    - ``openai_compatible``: the same at ``DIRECT_BASE_URL`` (Groq, vLLM, LM Studio...),
      with the key read from the env var named by ``DIRECT_API_KEY_ENV``.
    - ``ollama``: ``/api/chat`` at ``DIRECT_BASE_URL`` with ``format`` set to the schema.
    - ``gemini``: Gemini's OpenAI-compatible endpoint (``response_format`` json_schema), key
      from ``GEMINI_API_KEY``, model ``GEMINI_MODEL``; requests pass a client-side
      per-minute/per-day limiter (``GEMINI_RPM``/``GEMINI_RPD``) and a per-day quota
      429 raises ``DailyQuotaExhausted`` so the eval can checkpoint and resume.

    Temperature comes from ``LLM_TEMPERATURE`` (default 0); ``LLM_SEED`` is passed where
    supported. Token counts come from the API's usage report.
    """

    name = "direct"
    DEFAULT_MODELS: ClassVar[dict[str, str]] = {
        "anthropic": "claude-sonnet-5-5",
        "openai": "gpt-5-mini",
        "openai_compatible": "",
        "ollama": "llama3.1:8b",
        "gemini": "gemini-3.5-flash-lite",
    }
    DEFAULT_URLS: ClassVar[dict[str, str]] = {
        "anthropic": "https://api.anthropic.com/v1",
        "openai": "https://api.openai.com/v1",
        "openai_compatible": "",
        "ollama": "http://localhost:11434",
        # Gemini's OpenAI-compatible endpoint, which accepts response_format json_schema:
        # https://ai.google.dev/gemini-api/docs/openai (checked 2026-12-05).
        "gemini": GEMINI_OPENAI_URL,
    }
    KEY_VARS: ClassVar[dict[str, str]] = {
        "anthropic": "ANTHROPIC_API_KEY",
        "openai": "OPENAI_API_KEY",
        "gemini": "GEMINI_API_KEY",
    }

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        api = settings.direct_api
        if api not in self.DEFAULT_MODELS:
            raise ProviderError(
                "DIRECT_API must be anthropic, openai, openai_compatible, gemini or ollama"
            )
        self._api = api
        self._base = (settings.direct_base_url or self.DEFAULT_URLS[api]).rstrip("/")
        default_model = settings.gemini_model if api == "gemini" else self.DEFAULT_MODELS[api]
        self._model = settings.direct_model or default_model
        if not self._base or not self._model:
            raise ProviderError(f"DIRECT_API={api} needs DIRECT_BASE_URL and DIRECT_MODEL")
        self._key = ""
        if api != "ollama":
            key_var = self.KEY_VARS.get(api) or settings.direct_api_key_env
            if not key_var or not os.environ.get(key_var):
                raise ProviderError(f"{key_var or 'DIRECT_API_KEY_ENV'} is not set")
            self._key = os.environ[key_var]
        self._max_tokens = settings.max_tokens
        self._num_ctx = settings.ollama_num_ctx
        self._temperature = settings.temperature
        self._seed = settings.seed
        self._http = client or httpx.AsyncClient(timeout=settings.timeout_s)
        self._rate_limit_retries = settings.rate_limit_retries
        # Gemini's free tier counts requests per minute and per day, per project.
        self._limiter = (
            RequestLimiter(settings.gemini_rpm, settings.gemini_rpd) if api == "gemini" else None
        )

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self._http.aclose()

    async def _post(self, url: str, **kw: Any) -> httpx.Response:
        """POST, waiting out HTTP 429 as the API asks (Retry-After, reset headers or the
        body's retryDelay). A per-day quota error stops the run instead of waiting."""
        for attempt in range(self._rate_limit_retries + 1):
            if self._limiter is not None:
                await self._limiter.acquire()
            resp = await self._http.post(url, **kw)
            if resp.status_code != 429:
                return resp
            if is_daily_quota(resp.text):
                raise DailyQuotaExhausted(f"{self._api}: daily quota exhausted (HTTP 429)")
            if attempt == self._rate_limit_retries:
                return resp
            await asyncio.sleep(rate_limit_wait(resp.headers, attempt, resp.text))
        return resp

    def _temp(self, prompt: Prompt) -> float:
        return self._temperature if prompt.temperature is None else prompt.temperature

    def _seed_for(self, prompt: Prompt) -> int | None:
        return None if self._seed is None else self._seed + 7919 * prompt.sample

    async def complete(self, prompt: Prompt) -> Completion:
        start = time.perf_counter()
        try:
            if self._api == "anthropic":
                text, usage = await self._anthropic(prompt)
            elif self._api == "ollama":
                text, usage = await self._ollama(prompt)
            else:
                text, usage = await self._openai(prompt)
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderError(f"{self._api} call failed: {_describe(exc)}") from exc
        latency = (time.perf_counter() - start) * 1000
        if usage is None:
            return Completion.with_estimate(
                prompt,
                text,
                provider=self.name,
                backend=self._api,
                model=self._model,
                latency_ms=latency,
            )
        num_ctx = self._num_ctx if self._api == "ollama" else None
        return Completion(
            text=text,
            provider=self.name,
            backend=self._api,
            model=self._model,
            latency_ms=latency,
            prompt_tokens=usage[0],
            completion_tokens=usage[1],
            tokens_estimated=False,
            num_ctx=num_ctx,
            context_tight=context_tight(usage[0], self._max_tokens, num_ctx, prompt.purpose),
        )

    async def _anthropic(self, prompt: Prompt) -> tuple[str, tuple[int, int] | None]:
        body: dict[str, Any] = {
            "model": self._model,
            "max_tokens": self._max_tokens,
            "temperature": self._temp(prompt),
            "messages": [{"role": "user", "content": prompt.text}],
        }
        if prompt.schema:
            # Structured output as a forced tool call: the tool input is the reply.
            body["tools"] = [
                {"name": "reply", "description": "Your answer.", "input_schema": prompt.schema}
            ]
            body["tool_choice"] = {"type": "tool", "name": "reply"}
        resp = await self._post(
            f"{self._base}/messages",
            headers={"x-api-key": self._key, "anthropic-version": "2023-06-01"},
            json=body,
        )
        resp.raise_for_status()
        data = resp.json()
        blocks = data["content"]
        tool = next((b for b in blocks if b.get("type") == "tool_use"), None)
        text = json.dumps(tool["input"]) if tool else "".join(b.get("text", "") for b in blocks)
        u = data.get("usage") or {}
        usage = (int(u["input_tokens"]), int(u["output_tokens"])) if "input_tokens" in u else None
        return text, usage

    def _openai_formats(self, prompt: Prompt) -> list[dict[str, Any] | None]:
        if not prompt.schema:
            return [None]
        schema_format = {
            "type": "json_schema",
            "json_schema": {
                "name": f"{prompt.purpose}_reply",
                "schema": prompt.schema,
                "strict": False,
            },
        }
        return [schema_format, {"type": "json_object"}, None]

    async def _openai(self, prompt: Prompt) -> tuple[str, tuple[int, int] | None]:
        last: httpx.HTTPStatusError | None = None
        for fmt in self._openai_formats(prompt):
            for with_temperature in (True, False):
                body: dict[str, Any] = {
                    "model": self._model,
                    "max_completion_tokens": self._max_tokens,
                    "messages": [{"role": "user", "content": prompt.text}],
                }
                if fmt is not None:
                    body["response_format"] = fmt
                if with_temperature:
                    body["temperature"] = self._temp(prompt)
                # Gemini's OpenAI-compatible endpoint rejects "seed" with a 400
                # ('Unknown name "seed"'), so Gemini runs are not seeded.
                if self._api != "gemini" and (seed := self._seed_for(prompt)) is not None:
                    body["seed"] = seed
                resp = await self._post(
                    f"{self._base}/chat/completions",
                    headers={"authorization": f"Bearer {self._key}"},
                    json=body,
                )
                if resp.status_code == 400:
                    # Some models reject a response_format or a temperature: try simpler forms.
                    last = httpx.HTTPStatusError("400", request=resp.request, response=resp)
                    if "temperature" in resp.text and with_temperature:
                        continue
                    break
                resp.raise_for_status()
                data = resp.json()
                text = data["choices"][0]["message"]["content"] or ""
                u = data.get("usage") or {}
                usage = (
                    (int(u["prompt_tokens"]), int(u["completion_tokens"]))
                    if "prompt_tokens" in u
                    else None
                )
                return text, usage
        assert last is not None
        raise ProviderError(
            f"{self._api} rejected every request format: {last.response.text[:300]}"
        )

    async def _ollama(self, prompt: Prompt) -> tuple[str, tuple[int, int] | None]:
        options: dict[str, Any] = {
            "temperature": self._temp(prompt),
            "num_predict": self._max_tokens,
        }
        if (seed := self._seed_for(prompt)) is not None:
            options["seed"] = seed
        if self._num_ctx:
            # Ollama silently drops the start of a prompt longer than its context window.
            options["num_ctx"] = self._num_ctx
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [{"role": "user", "content": prompt.text}],
            "stream": False,
            "options": options,
        }
        if prompt.schema:
            body["format"] = prompt.schema
        resp = await self._post(f"{self._base}/api/chat", json=body)
        resp.raise_for_status()
        data = resp.json()
        text = data["message"]["content"]
        usage = (
            (int(data["prompt_eval_count"]), int(data["eval_count"]))
            if "prompt_eval_count" in data and "eval_count" in data
            else None
        )
        return text, usage


def context_tight(prompt_tokens: int, max_tokens: int, num_ctx: int | None, purpose: str) -> bool:
    """True, with a warning, when the prompt plus the largest allowed answer exceed num_ctx.

    Ollama doesn't fail then: it drops the start of the prompt or stops the answer early,
    so the only sign is this check.
    """
    if not num_ctx or prompt_tokens + max_tokens <= num_ctx:
        return False
    log.warning(
        "%s: prompt %d tokens + max answer %d > num_ctx %d; Ollama may cut the prompt or answer",
        purpose,
        prompt_tokens,
        max_tokens,
        num_ctx,
    )
    return True


def _describe(exc: BaseException) -> str:
    """Exception text with its type: some (httpx timeouts) have an empty message."""
    text = str(exc).strip()
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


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
        elif prompt.purpose == "verify":
            # The rules can't review a fix; the mock accepts so the pipeline can be exercised.
            refs = prompt.context.get("refs", [])
            text = json.dumps(
                {
                    "checks": [
                        {"ref": r, "kind": "error", "explained": True, "why": "mock"} for r in refs
                    ],
                    "verdict": "accept",
                }
            )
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
    if settings.llm_provider == "gemini":
        return DirectProvider(replace(settings, direct_api="gemini"))
    if settings.llm_provider == "mock":
        return MockProvider()
    raise ProviderError(
        f"LLM_PROVIDER must be router, direct, gemini or mock, not {settings.llm_provider!r}"
    )
