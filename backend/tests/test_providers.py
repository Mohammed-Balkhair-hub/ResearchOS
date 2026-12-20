"""Provider adapters against a local mock of each vendor's HTTP API.

No network and no keys: a tiny FastAPI app imitates the Anthropic, OpenAI/OpenRouter and Gemini
endpoints, and the real SDKs are pointed at it. This checks what cannot be checked without paying:
that every request the adapters build is accepted by the installed SDK version, carries the
expected fields, and that replies, usage and streams are parsed correctly.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
os.environ.setdefault("RESEARCHOS_DATA_DIR", tempfile.mkdtemp(prefix="researchos-test-"))

from core import config  # noqa: E402
from core.db import Database  # noqa: E402
from core.llm_client import LLMClient, LLMError  # noqa: E402
from core.schemas import LLMCritique, LLMMatrix, LLMQueryPlan, LLMReadingPlan, LLMStanceBatch, LLMSubfieldAssessment, LLMSubproblems, LLMTriage  # noqa: E402

PLAN = json.dumps({"queries": ["sparse autoencoders features", "dictionary learning interpretability"], "scope_note": "ok"})
seen: list[dict] = []
mock = FastAPI()


def sse(events: list[tuple[str | None, dict | str]]) -> StreamingResponse:
    def gen():
        for name, data in events:
            if name:
                yield f"event: {name}\n"
            yield f"data: {data if isinstance(data, str) else json.dumps(data)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


@mock.post("/anthropic/v1/messages")
async def anthropic_messages(request: Request):
    body = await request.json()
    seen.append({"api": "anthropic", "beta": request.headers.get("anthropic-beta", ""), "body": body})
    if body["model"] == "claude-refuses":
        return {"id": "msg_r", "type": "message", "role": "assistant", "model": body["model"], "content": [],
                "stop_reason": "refusal", "stop_sequence": None, "usage": {"input_tokens": 9, "output_tokens": 0}}
    if body["model"] == "legacy-model" and ("output_config" in body or "fallbacks" in body):
        return JSONResponse({"type": "error", "error": {"type": "invalid_request_error", "message": "output_config: unsupported"}}, status_code=400)
    usage = {"input_tokens": 120, "output_tokens": 30, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    if body.get("stream"):
        start = {"id": "msg_s", "type": "message", "role": "assistant", "model": body["model"], "content": [],
                 "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 120, "output_tokens": 1}}
        return sse([
            ("message_start", {"type": "message_start", "message": start}),
            ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Grounded "}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "answer [1]."}}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 30}}),
            ("message_stop", {"type": "message_stop"}),
        ])
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"],
            "content": [{"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "text", "text": PLAN}],
            "stop_reason": "end_turn", "stop_sequence": None, "usage": usage}


@mock.post("/openai/chat/completions")
async def openai_chat(request: Request):
    body = await request.json()
    seen.append({"api": "openai", "referer": request.headers.get("http-referer", ""), "title": request.headers.get("x-title", ""), "body": body})
    if body["model"] == "no-json-mode" and "response_format" in body:
        return JSONResponse({"error": {"message": "response_format is not supported", "type": "invalid_request_error"}}, status_code=400)
    if body["model"] == "missing-model":
        return JSONResponse({"error": {"message": "The model does not exist", "type": "invalid_request_error", "code": "model_not_found"}}, status_code=404)
    usage = {"prompt_tokens": 200, "completion_tokens": 40, "total_tokens": 240}
    if "usage" in body:  # OpenRouter's usage accounting
        usage["cost"] = 0.00042
    if body.get("stream"):
        def chunk(delta: dict, finish=None, with_usage=False) -> dict:
            out = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": body["model"],
                   "choices": [] if with_usage else [{"index": 0, "delta": delta, "finish_reason": finish}]}
            if with_usage:
                out["usage"] = usage
            return out
        return sse([(None, chunk({"role": "assistant", "content": "Grounded "})), (None, chunk({"content": "answer [1]."})),
                    (None, chunk({}, "stop")), (None, chunk({}, with_usage=True)), (None, "[DONE]")])
    return {"id": "c1", "object": "chat.completion", "created": 1, "model": body["model"],
            "choices": [{"index": 0, "message": {"role": "assistant", "content": PLAN}, "finish_reason": "stop"}], "usage": usage}


@mock.post("/gemini/{version}/models/{call}")
async def gemini_generate(version: str, call: str, request: Request):
    body = await request.json()
    model, method = call.split(":")
    seen.append({"api": "gemini", "model": model, "method": method, "body": body})
    usage = {"promptTokenCount": 300, "candidatesTokenCount": 50, "thoughtsTokenCount": 25, "totalTokenCount": 375}
    def reply(text: str) -> dict:
        return {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": "STOP"}], "usageMetadata": usage}
    if method == "streamGenerateContent":
        return sse([(None, reply("Grounded ")), (None, reply("answer [1]."))])
    return reply(PLAN)


@pytest.fixture(scope="module")
def base_url():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(mock, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


def make_llm(tmp_path, base_url: str, provider: str, models: dict[str, str]) -> LLMClient:
    """A real LLMClient whose SDK client for `provider` talks to the mock server."""
    config.reset_cache()
    config.update_settings({"provider": provider, "api_keys": {provider: "test-key"}, "models": models, "run_budget_usd": 0})
    llm = LLMClient(Database(tmp_path / f"{provider}.sqlite3"))
    if provider == "anthropic":
        import anthropic

        client = anthropic.AsyncAnthropic(api_key="test-key", base_url=f"{base_url}/anthropic", max_retries=0)
    elif provider == "gemini":
        from google import genai
        from google.genai import types

        client = genai.Client(api_key="test-key", http_options=types.HttpOptions(base_url=f"{base_url}/gemini"))
    else:
        import openai

        headers = config.OPENROUTER_HEADERS if provider == "openrouter" else None
        client = openai.AsyncOpenAI(api_key="test-key", base_url=f"{base_url}/openai", default_headers=headers, max_retries=0)
    llm._clients[(provider, "test-key")] = client
    return llm


async def collect(stream) -> str:
    return "".join([delta async for delta in stream])


def test_every_llm_schema_is_accepted_by_anthropic_structured_outputs():
    import anthropic

    for schema in (LLMQueryPlan, LLMTriage, LLMStanceBatch, LLMMatrix, LLMSubproblems, LLMSubfieldAssessment, LLMReadingPlan, LLMCritique):
        out = anthropic.transform_schema(schema)
        assert out["type"] == "object" and out.get("additionalProperties") is False


def test_anthropic_adapter(tmp_path, base_url):
    seen.clear()
    llm = make_llm(tmp_path, base_url, "anthropic", {"lite": "claude-haiku-5-5", "workhorse": "claude-sonnet-5-5", "reasoning": "claude-opus-5-5"})

    async def go():
        plan = await llm.structured("lite", LLMQueryPlan, "Plan a search", system="You are a librarian.", purpose="p")
        fallback_plan = await llm.structured("workhorse", LLMQueryPlan, "Plan another search", purpose="p")
        text = await collect(llm.stream("reasoning", "Answer", system="Be brief.", purpose="chat"))
        return plan, fallback_plan, text

    plan, fallback_plan, text = asyncio.run(go())
    assert plan.queries[0] == "sparse autoencoders features" and fallback_plan == plan
    assert text == "Grounded answer [1]."
    lite, workhorse, stream = (c for c in seen if c["api"] == "anthropic")
    # Structured outputs are requested natively, thinking is left on its default, no sampling parameters.
    assert lite["body"]["output_config"]["format"]["type"] == "json_schema" and lite["body"]["system"] == "You are a librarian."
    assert lite["body"]["max_tokens"] >= 16000 and not {"temperature", "top_p", "thinking"} & set(lite["body"])
    assert "fallbacks" not in lite["body"]  # Haiku has no server-side refusal fallback
    assert workhorse["body"]["fallbacks"] == "default" and "server-side-fallback" in workhorse["beta"]
    assert stream["body"]["stream"] is True and stream["body"]["fallbacks"] == "default"
    calls = llm.db.query("SELECT model, input_tokens, output_tokens, cost_usd FROM llm_calls ORDER BY id")
    assert [c["model"] for c in calls] == ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]
    assert calls[0]["cost_usd"] == pytest.approx((120 * 0.10 + 30 * 0.50) / 1e6)
    assert calls[2]["input_tokens"] == 120 and calls[2]["output_tokens"] == 30
    assert calls[2]["cost_usd"] == pytest.approx((120 * 4.0 + 30 * 20.0) / 1e6)


def test_anthropic_falls_back_to_plain_requests_and_reports_refusals(tmp_path, base_url):
    seen.clear()
    llm = make_llm(tmp_path, base_url, "anthropic", {"lite": "legacy-model", "workhorse": "claude-refuses", "reasoning": "x"})

    async def go():
        plan = await llm.structured("lite", LLMQueryPlan, "Plan", purpose="p")
        again = await llm.structured("lite", LLMQueryPlan, "Plan differently", purpose="p")
        with pytest.raises(LLMError, match="declined"):
            await llm.structured("workhorse", LLMQueryPlan, "Plan", purpose="p")
        return plan, again

    plan, again = asyncio.run(go())
    assert plan.queries and again.queries
    legacy = [c for c in seen if c["body"]["model"] == "legacy-model"]
    # First call: rich attempt rejected, plain retry. Second call: goes straight to plain.
    assert ["output_config" in c["body"] for c in legacy] == [True, False, False]


@pytest.mark.parametrize("provider", ["openai", "openrouter"])
def test_openai_compatible_adapters(tmp_path, base_url, provider):
    seen.clear()
    llm = make_llm(tmp_path, base_url, provider, {"lite": "gpt-6-luna", "workhorse": "no-json-mode", "reasoning": "gpt-6.2-sol"})

    async def go():
        plan = await llm.structured("lite", LLMQueryPlan, "Plan a search", system="sys", purpose="p")
        degraded = await llm.structured("workhorse", LLMQueryPlan, "Plan a search", purpose="p")
        text = await collect(llm.stream("reasoning", "Answer", purpose="chat"))
        return plan, degraded, text

    plan, degraded, text = asyncio.run(go())
    assert plan.queries and degraded == plan and text == "Grounded answer [1]."
    first = seen[0]["body"]
    assert first["response_format"] == {"type": "json_object"} and first["messages"][0] == {"role": "system", "content": "sys"}
    assert "temperature" not in first
    assert ["response_format" in c["body"] for c in seen if c["body"]["model"] == "no-json-mode"] == [True, False]
    stream = seen[-1]["body"]
    assert stream["stream"] is True and stream["stream_options"] == {"include_usage": True}
    calls = llm.db.query("SELECT model, input_tokens, output_tokens, cost_usd FROM llm_calls ORDER BY id")
    assert (calls[-1]["input_tokens"], calls[-1]["output_tokens"]) == (200, 40)
    if provider == "openrouter":
        assert seen[0]["title"] == "ResearchOS" and seen[0]["referer"]
        assert first["max_tokens"] and first["usage"] == {"include": True}
        assert calls[0]["cost_usd"] == pytest.approx(0.00042)  # the provider-reported cost wins
    else:
        assert first["max_completion_tokens"] >= 16000 and "max_tokens" not in first
        assert calls[0]["cost_usd"] == pytest.approx((200 * 0.10 + 40 * 0.50) / 1e6)


def test_openai_missing_model_is_explained(tmp_path, base_url):
    llm = make_llm(tmp_path, base_url, "openai", {"lite": "missing-model", "workhorse": "x", "reasoning": "x"})
    result = asyncio.run(llm_test(llm))
    assert "missing-model" in result and "Settings" in result


async def llm_test(llm: LLMClient) -> str:
    try:
        await llm.test("lite")
    except LLMError as exc:
        return str(exc)
    return ""


def test_gemini_adapter(tmp_path, base_url):
    seen.clear()
    llm = make_llm(tmp_path, base_url, "gemini", {"lite": "gemini-3.1-flash-lite", "workhorse": "gemini-3.8-flash", "reasoning": "gemini-3.1-pro-preview"})

    async def go():
        plan = await llm.structured("lite", LLMQueryPlan, "Plan a search", system="sys", purpose="p")
        text = await collect(llm.stream("reasoning", "Answer", purpose="chat"))
        return plan, text

    plan, text = asyncio.run(go())
    assert plan.queries and text == "Grounded answer [1]."
    call, stream = seen
    assert call["model"] == "gemini-3.1-flash-lite" and call["method"] == "generateContent"
    assert call["body"]["generationConfig"]["responseMimeType"] == "application/json"
    assert call["body"]["systemInstruction"]["parts"][0]["text"] == "sys"
    assert stream["method"] == "streamGenerateContent" and stream["model"] == "gemini-3.1-pro-preview"
    calls = llm.db.query("SELECT input_tokens, output_tokens, cost_usd FROM llm_calls ORDER BY id")
    # Thinking tokens are billed as output.
    assert (calls[0]["input_tokens"], calls[0]["output_tokens"]) == (300, 75)
    assert calls[0]["cost_usd"] == pytest.approx((300 * 0.25 + 75 * 1.50) / 1e6)
    assert (calls[1]["input_tokens"], calls[1]["output_tokens"]) == (300, 75)
