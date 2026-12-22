"""Provider-agnostic async LLM client: Gemini, OpenAI, Anthropic and OpenRouter.

What every call gets, regardless of provider:
  * tier routing        — 'lite' | 'reader' | 'workhorse' | 'chat' | 'gaps' | 'reasoning' resolve to the model IDs in Settings
  * structured output   — a Pydantic schema is enforced; invalid JSON is fed back for a corrective retry
  * response cache      — identical (model, prompt, schema) requests are answered from SQLite for free,
                          which is what makes incremental updates cheap and re-runs idempotent
  * cost accounting     — exact input/output tokens and estimated USD logged per call
  * budget guard        — a job stops before it exceeds the per-run budget from Settings
  * concurrency limits  — per tier, so parallel extraction does not trip provider rate limits

Sampling parameters (temperature, top_p) are deliberately never sent: current reasoning models
from all three vendors reject non-default values.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import re
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator, TypeVar

import httpx
from pydantic import BaseModel, ValidationError
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential_jitter

from . import config
from .db import Database

T = TypeVar("T", bound=BaseModel)

# Anthropic server-side refusal fallback: if a safety classifier declines a request (plausible for
# e.g. biology or security literature), the API re-runs it on a fallback model inside the same call.
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_FALLBACK_MODELS = ("claude-opus-5", "claude-sonnet-5-5", "claude-fable-5", "claude-mythos-5")

_TRANSIENT_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}
_CONCURRENCY = {"lite": 8, "reader": 4, "workhorse": 4, "chat": 2, "gaps": 4, "reasoning": 2}


class LLMError(Exception):
    """A model call failed in a way the user should see."""


class LLMNotConfigured(LLMError):
    """No API key (or SDK) for the selected provider."""


class BudgetExceeded(LLMError):
    """The per-run budget from Settings was reached."""


@dataclass
class LLMContext:
    """Who to bill a call to."""

    workspace_id: str | None = None
    run_id: str | None = None


@dataclass
class _Reply:
    text: str
    input_tokens: int
    output_tokens: int
    model: str  # the model that actually served the request
    cost_usd: float | None = None  # provider-reported cost, when available (OpenRouter)


def _status_of(exc: BaseException) -> int | None:
    for attr in ("status_code", "code", "status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            return value
    return None


def _is_transient(exc: BaseException) -> bool:
    if isinstance(exc, (httpx.TransportError, asyncio.TimeoutError, ConnectionError)):
        return True
    if type(exc).__name__ in ("APIConnectionError", "APITimeoutError"):
        return True
    return _status_of(exc) in _TRANSIENT_STATUS


def extract_json(text: str) -> Any:
    """Parse the first JSON object in a model reply, tolerating code fences and stray prose."""
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.S)
    if fence:
        cleaned = fence.group(1).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    start = cleaned.find("{")
    if start == -1:
        raise ValueError("no JSON object found in the reply")
    obj, _ = json.JSONDecoder().raw_decode(cleaned[start:])
    return obj


class LLMClient:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._clients: dict[tuple[str, str], Any] = {}
        self._plain: set[tuple[str, str]] = set()  # (provider, model) pairs that rejected native JSON mode
        self._sems: dict[str, asyncio.Semaphore] = {}
        self._openrouter_prices: dict[str, tuple[float, float]] | None = None
        self._model_lists: dict[str, tuple[float, list[str]]] = {}

    # ── configuration ─────────────────────────────────────────────────────

    @staticmethod
    def sdk_available(provider: str) -> bool:
        try:
            return importlib.util.find_spec(config.PRESETS[provider]["module"]) is not None
        except (ImportError, ValueError):
            return False

    def ready(self) -> bool:
        s = config.load_settings()
        return bool(s.api_keys.get(s.provider)) and self.sdk_available(s.provider)

    def model_for(self, tier: str) -> str:
        return getattr(config.load_settings().models, tier)

    def _resolve(self, tier: str) -> tuple[str, str, str]:
        s = config.load_settings()
        key = s.api_keys.get(s.provider, "")
        label = config.PRESETS[s.provider]["label"]
        if not key:
            raise LLMNotConfigured(f"No API key for {label}. Add one in Settings.")
        if not self.sdk_available(s.provider):
            raise LLMNotConfigured(f"The Python SDK for {label} is not installed in the backend.")
        return s.provider, getattr(s.models, tier), key

    def _sem(self, tier: str) -> asyncio.Semaphore:
        if tier not in self._sems:
            self._sems[tier] = asyncio.Semaphore(_CONCURRENCY.get(tier, 2))
        return self._sems[tier]

    def _client(self, provider: str, key: str) -> Any:
        cache_key = (provider, key)
        if cache_key in self._clients:
            return self._clients[cache_key]
        if provider == "anthropic":
            import anthropic

            client = anthropic.AsyncAnthropic(api_key=key, max_retries=3)
        elif provider == "openai":
            import openai

            client = openai.AsyncOpenAI(api_key=key, max_retries=3)
        elif provider == "openrouter":
            import openai

            client = openai.AsyncOpenAI(
                api_key=key, base_url=config.OPENROUTER_BASE_URL, default_headers=config.OPENROUTER_HEADERS, max_retries=3
            )
        elif provider == "gemini":
            from google import genai

            client = genai.Client(api_key=key)
        else:  # pragma: no cover - guarded by the Settings schema
            raise LLMError(f"Unknown provider: {provider}")
        self._clients[cache_key] = client
        return client

    # ── public API ────────────────────────────────────────────────────────

    async def text(self, tier: str, prompt: str, *, system: str = "", purpose: str, ctx: LLMContext | None = None,
                   max_tokens: int = 4000, cache: bool = True) -> str:
        provider, model, key = self._resolve(tier)
        cache_key = self._cache_key(provider, model, system, prompt, "")
        if cache and (hit := self.db.cache_get(cache_key)) is not None:
            self._log(ctx, provider, model, tier, purpose, _Reply(hit, 0, 0, model), cached=True, latency_ms=0)
            return hit
        reply = await self._invoke(provider, model, key, tier, system, prompt, max_tokens, None, purpose, ctx)
        if cache:
            self.db.cache_put(cache_key, reply.text)
        return reply.text

    async def structured(self, tier: str, schema: type[T], prompt: str, *, system: str = "", purpose: str,
                         ctx: LLMContext | None = None, max_tokens: int = 8000, cache: bool = True) -> T:
        provider, model, key = self._resolve(tier)
        schema_json = json.dumps(schema.model_json_schema(), separators=(",", ":"))
        full_prompt = (
            f"{prompt}\n\nReturn ONLY one JSON object conforming to this JSON Schema. No prose, no code fences.\n{schema_json}"
        )
        cache_key = self._cache_key(provider, model, system, full_prompt, schema.__name__)
        if cache and (hit := self.db.cache_get(cache_key)) is not None:
            try:
                obj = schema.model_validate_json(hit)
                self._log(ctx, provider, model, tier, purpose, _Reply(hit, 0, 0, model), cached=True, latency_ms=0)
                return obj
            except ValidationError:
                pass  # schema changed since it was cached; fall through and refresh

        attempt_prompt = full_prompt
        last_error: Exception | None = None
        for _ in range(3):
            reply = await self._invoke(provider, model, key, tier, system, attempt_prompt, max_tokens, schema, purpose, ctx)
            try:
                obj = schema.model_validate(extract_json(reply.text))
            except (ValueError, ValidationError) as exc:
                last_error = exc
                attempt_prompt = (
                    f"{full_prompt}\n\nYour previous reply was rejected.\nReply:\n{reply.text[:1500]}\n\n"
                    f"Problem: {str(exc)[:600]}\nSend the corrected JSON object only."
                )
                continue
            if cache:
                self.db.cache_put(cache_key, obj.model_dump_json())
            return obj
        raise LLMError(f"{purpose}: {model} returned invalid JSON three times ({last_error})")

    async def stream(self, tier: str, prompt: str, *, system: str = "", purpose: str, ctx: LLMContext | None = None,
                     max_tokens: int = 8000) -> AsyncIterator[str]:
        """Yield text deltas; usage is logged when the stream completes."""
        provider, model, key = self._resolve(tier)
        started = time.monotonic()
        usage = _Reply("", 0, 0, model)
        try:
            async with self._sem(tier):
                if provider == "anthropic":
                    gen = self._anthropic_stream(model, key, system, prompt, max_tokens, usage)
                elif provider == "gemini":
                    gen = self._gemini_stream(model, key, system, prompt, max_tokens, usage)
                else:
                    gen = self._openai_stream(provider, model, key, system, prompt, max_tokens, usage)
                async for delta in gen:
                    usage.text += delta
                    yield delta
        except LLMError:
            raise
        except Exception as exc:
            raise self._friendly(exc, provider, model) from exc
        finally:
            if usage.input_tokens or usage.output_tokens:
                await self._price(provider, usage)
                self._log(ctx, provider, model, tier, purpose, usage, cached=False, latency_ms=int((time.monotonic() - started) * 1000))

    async def test(self, tier: str) -> dict:
        provider, model, _ = self._resolve(tier)
        started = time.monotonic()
        reply = await self.text(tier, "Reply with the single word: ok", purpose="connection_test", max_tokens=200, cache=False)
        return {
            "ok": True,
            "model": model,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "message": f"{config.PRESETS[provider]['label']} answered: {reply.strip()[:60] or '(empty reply)'}",
        }

    async def list_models(self, provider: str) -> list[str]:
        """The provider's live model IDs (cached for six hours). Empty when unavailable."""
        cached = self._model_lists.get(provider)
        if cached and time.time() - cached[0] < 6 * 3600:
            return cached[1]
        key = config.load_settings().api_keys.get(provider, "")
        ids: list[str] = []
        try:
            if provider == "openrouter":
                ids = sorted(await self._load_openrouter_prices())
            elif not key or not self.sdk_available(provider):
                return []
            elif provider == "anthropic":
                ids = [m.id async for m in self._client(provider, key).models.list()]
            elif provider == "openai":
                ids = sorted(
                    m.id async for m in self._client(provider, key).models.list()
                    if re.match(r"^(gpt-|o\d|chatgpt-)", m.id) and not re.search(r"audio|realtime|image|tts|transcribe|search|embedding", m.id)
                )
            elif provider == "gemini":
                pager = await self._client(provider, key).aio.models.list()
                ids = sorted(
                    m.name.removeprefix("models/") async for m in pager
                    if m.name and "gemini" in m.name and not re.search(r"image|tts|audio|embedding|live|robotics", m.name)
                )
        except Exception:
            return cached[1] if cached else []
        self._model_lists[provider] = (time.time(), ids)
        return ids

    # ── invocation ────────────────────────────────────────────────────────

    @staticmethod
    def _cache_key(provider: str, model: str, system: str, prompt: str, schema: str) -> str:
        blob = json.dumps([provider, model, system, prompt, schema], ensure_ascii=False)
        return hashlib.sha256(blob.encode()).hexdigest()

    async def _invoke(self, provider: str, model: str, key: str, tier: str, system: str, prompt: str, max_tokens: int,
                      schema: type[BaseModel] | None, purpose: str, ctx: LLMContext | None) -> _Reply:
        self._check_budget(ctx)
        started = time.monotonic()
        try:
            async with self._sem(tier):
                async for attempt in AsyncRetrying(
                    stop=stop_after_attempt(4), wait=wait_exponential_jitter(initial=2, max=30),
                    retry=retry_if_exception(_is_transient), reraise=True,
                ):
                    with attempt:
                        if provider == "anthropic":
                            reply = await self._anthropic(model, key, system, prompt, max_tokens, schema)
                        elif provider == "gemini":
                            reply = await self._gemini(model, key, system, prompt, max_tokens, schema)
                        else:
                            reply = await self._openai(provider, model, key, system, prompt, max_tokens, schema)
        except LLMError:
            raise
        except Exception as exc:
            raise self._friendly(exc, provider, model) from exc
        await self._price(provider, reply)
        self._log(ctx, provider, model, tier, purpose, reply, cached=False, latency_ms=int((time.monotonic() - started) * 1000))
        return reply

    def _check_budget(self, ctx: LLMContext | None) -> None:
        if not ctx or not ctx.run_id:
            return
        budget = config.load_settings().run_budget_usd
        if budget > 0 and self.db.run_cost(ctx.run_id)["cost_usd"] >= budget:
            raise BudgetExceeded(f"Run budget of ${budget:.2f} reached. Raise it in Settings to continue.")

    @staticmethod
    def _friendly(exc: Exception, provider: str, model: str) -> LLMError:
        label = config.PRESETS[provider]["label"]
        status = _status_of(exc)
        detail = str(getattr(exc, "message", "") or exc)[:300]
        if status in (401, 403):
            return LLMError(f"{label} rejected the API key ({status}). Check it in Settings.")
        if status == 404:
            return LLMError(f"{label} does not know the model '{model}'. Pick another model ID in Settings.")
        if status == 429:
            return LLMError(f"{label} rate limit or quota reached: {detail}")
        if status == 402:
            return LLMError(f"{label} reports insufficient credit: {detail}")
        return LLMError(f"{label} call failed ({model}): {detail}")

    async def _price(self, provider: str, reply: _Reply) -> None:
        if reply.cost_usd is not None:
            return
        price = None
        if provider == "openrouter":
            price = (await self._load_openrouter_prices()).get(reply.model) or config.price_for(reply.model)
        else:
            price = config.price_for(reply.model)
        if price:
            reply.cost_usd = (reply.input_tokens * price[0] + reply.output_tokens * price[1]) / 1_000_000

    def _log(self, ctx: LLMContext | None, provider: str, model: str, tier: str, purpose: str, reply: _Reply, *,
             cached: bool, latency_ms: int) -> None:
        self.db.log_call(
            workspace_id=ctx.workspace_id if ctx else None,
            run_id=ctx.run_id if ctx else None,
            provider=provider, model=reply.model or model, tier=tier, purpose=purpose,
            input_tokens=reply.input_tokens, output_tokens=reply.output_tokens,
            cost_usd=0.0 if cached else (reply.cost_usd or 0.0),
            priced=cached or reply.cost_usd is not None, cached=cached, latency_ms=latency_ms,
        )

    async def _load_openrouter_prices(self) -> dict[str, tuple[float, float]]:
        if self._openrouter_prices is None:
            prices: dict[str, tuple[float, float]] = {}
            try:
                async with httpx.AsyncClient(timeout=20) as http:
                    res = await http.get(f"{config.OPENROUTER_BASE_URL}/models")
                    res.raise_for_status()
                    for m in res.json().get("data", []):
                        p = m.get("pricing") or {}
                        try:
                            prices[m["id"]] = (float(p.get("prompt", 0)) * 1e6, float(p.get("completion", 0)) * 1e6)
                        except (TypeError, ValueError, KeyError):
                            continue
            except Exception:
                return {}
            self._openrouter_prices = prices
        return self._openrouter_prices

    # ── Anthropic ─────────────────────────────────────────────────────────

    @staticmethod
    def _anthropic_reply(resp: Any, model: str) -> _Reply:
        if resp.stop_reason == "refusal":
            raise LLMError("Claude declined this request (safety refusal). Try rephrasing or another model.")
        text = "".join(block.text for block in resp.content if block.type == "text")
        u = resp.usage
        input_tokens = (u.input_tokens or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0)
        return _Reply(text, input_tokens, u.output_tokens or 0, getattr(resp, "model", None) or model)

    async def _anthropic(self, model: str, key: str, system: str, prompt: str, max_tokens: int,
                         schema: type[BaseModel] | None) -> _Reply:
        import anthropic

        client = self._client("anthropic", key)
        # Thinking is on by default on current Claude models and shares max_tokens with the answer.
        base: dict[str, Any] = {"model": model, "max_tokens": max(max_tokens, 16000), "messages": [{"role": "user", "content": prompt}]}
        if system:
            base["system"] = system
        rich = ("anthropic", model) not in self._plain
        if rich:
            extra: dict[str, Any] = {}
            if schema is not None:
                extra["output_config"] = {"format": {"type": "json_schema", "schema": anthropic.transform_schema(schema)}}
            try:
                if model.startswith(_FALLBACK_MODELS):
                    resp = await client.beta.messages.create(**base, **extra, betas=[_FALLBACK_BETA], fallbacks="default")
                else:
                    resp = await client.messages.create(**base, **extra)
                return self._anthropic_reply(resp, model)
            except anthropic.BadRequestError:
                # Older or third-party-routed models may not accept structured outputs / fallbacks.
                # Retry once as a plain request; the JSON contract is still enforced by validation.
                resp = await client.messages.create(**base)
                self._plain.add(("anthropic", model))
                return self._anthropic_reply(resp, model)
        return self._anthropic_reply(await client.messages.create(**base), model)

    async def _anthropic_stream(self, model: str, key: str, system: str, prompt: str, max_tokens: int,
                                usage: _Reply) -> AsyncIterator[str]:
        import anthropic

        client = self._client("anthropic", key)
        base: dict[str, Any] = {"model": model, "max_tokens": max(max_tokens, 32000), "messages": [{"role": "user", "content": prompt}]}
        if system:
            base["system"] = system
        use_fallback = model.startswith(_FALLBACK_MODELS) and ("anthropic", model) not in self._plain
        emitted = False
        try:
            manager = (
                client.beta.messages.stream(**base, betas=[_FALLBACK_BETA], fallbacks="default")
                if use_fallback else client.messages.stream(**base)
            )
            async with manager as stream:
                async for text in stream.text_stream:
                    emitted = True
                    yield text
                final = await stream.get_final_message()
        except anthropic.BadRequestError:
            if not use_fallback or emitted:
                raise
            self._plain.add(("anthropic", model))
            async with client.messages.stream(**base) as stream:
                async for text in stream.text_stream:
                    yield text
                final = await stream.get_final_message()
        reply = self._anthropic_reply(final, model)
        usage.input_tokens, usage.output_tokens, usage.model = reply.input_tokens, reply.output_tokens, reply.model

    # ── OpenAI + OpenRouter (same SDK) ────────────────────────────────────

    def _openai_kwargs(self, provider: str, model: str, system: str, prompt: str, max_tokens: int) -> dict[str, Any]:
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        kwargs: dict[str, Any] = {"model": model, "messages": messages}
        if provider == "openai":
            # Reasoning tokens count against this cap, so leave generous headroom.
            kwargs["max_completion_tokens"] = max(max_tokens, 16000)
        else:
            kwargs["max_tokens"] = max_tokens
            kwargs["extra_body"] = {"usage": {"include": True}}  # ask OpenRouter to report the real cost
        return kwargs

    @staticmethod
    def _openai_usage(usage_obj: Any) -> tuple[int, int, float | None]:
        if usage_obj is None:
            return 0, 0, None
        cost = getattr(usage_obj, "cost", None)
        if cost is None:
            cost = (getattr(usage_obj, "model_extra", None) or {}).get("cost")
        return usage_obj.prompt_tokens or 0, usage_obj.completion_tokens or 0, float(cost) if isinstance(cost, (int, float)) else None

    async def _openai(self, provider: str, model: str, key: str, system: str, prompt: str, max_tokens: int,
                      schema: type[BaseModel] | None) -> _Reply:
        import openai

        client = self._client(provider, key)
        kwargs = self._openai_kwargs(provider, model, system, prompt, max_tokens)
        json_mode = schema is not None and (provider, model) not in self._plain
        try:
            resp = await client.chat.completions.create(**kwargs, **({"response_format": {"type": "json_object"}} if json_mode else {}))
        except openai.BadRequestError:
            if not json_mode:
                raise
            resp = await client.chat.completions.create(**kwargs)  # model without JSON mode
            self._plain.add((provider, model))
        choice = resp.choices[0]
        if choice.finish_reason == "content_filter":
            raise LLMError("The provider's content filter blocked this request.")
        input_tokens, output_tokens, cost = self._openai_usage(resp.usage)
        return _Reply(choice.message.content or "", input_tokens, output_tokens, getattr(resp, "model", None) or model, cost)

    async def _openai_stream(self, provider: str, model: str, key: str, system: str, prompt: str, max_tokens: int,
                             usage: _Reply) -> AsyncIterator[str]:
        client = self._client(provider, key)
        kwargs = self._openai_kwargs(provider, model, system, prompt, max_tokens)
        stream = await client.chat.completions.create(**kwargs, stream=True, stream_options={"include_usage": True})
        async for chunk in stream:
            if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content
            if getattr(chunk, "usage", None):
                usage.input_tokens, usage.output_tokens, usage.cost_usd = self._openai_usage(chunk.usage)

    # ── Gemini ────────────────────────────────────────────────────────────

    @staticmethod
    def _gemini_config(system: str, max_tokens: int, json_mode: bool) -> Any:
        from google.genai import types

        return types.GenerateContentConfig(
            system_instruction=system or None,
            max_output_tokens=max(max_tokens, 12000),  # thinking tokens share this cap
            response_mime_type="application/json" if json_mode else None,
        )

    @staticmethod
    def _gemini_usage(meta: Any) -> tuple[int, int]:
        if meta is None:
            return 0, 0
        return meta.prompt_token_count or 0, (meta.candidates_token_count or 0) + (getattr(meta, "thoughts_token_count", 0) or 0)

    async def _gemini(self, model: str, key: str, system: str, prompt: str, max_tokens: int,
                      schema: type[BaseModel] | None) -> _Reply:
        client = self._client("gemini", key)
        resp = await client.aio.models.generate_content(
            model=model, contents=prompt, config=self._gemini_config(system, max_tokens, schema is not None)
        )
        text = resp.text or ""
        if not text:
            feedback = getattr(resp, "prompt_feedback", None)
            if feedback is not None and getattr(feedback, "block_reason", None):
                raise LLMError(f"Gemini blocked this request ({feedback.block_reason}).")
        input_tokens, output_tokens = self._gemini_usage(resp.usage_metadata)
        return _Reply(text, input_tokens, output_tokens, model)

    async def _gemini_stream(self, model: str, key: str, system: str, prompt: str, max_tokens: int,
                             usage: _Reply) -> AsyncIterator[str]:
        client = self._client("gemini", key)
        stream = await client.aio.models.generate_content_stream(
            model=model, contents=prompt, config=self._gemini_config(system, max_tokens, False)
        )
        async for chunk in stream:
            if chunk.text:
                yield chunk.text
            if chunk.usage_metadata is not None:
                usage.input_tokens, usage.output_tokens = self._gemini_usage(chunk.usage_metadata)
