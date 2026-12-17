"""The gateway honors explicit provider configuration."""
import json
import asyncio

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic import SecretStr

from app.ai.gateway import ModelGateway, ModelProviderUnavailableError
from app.core.config import settings


def test_fake_provider_is_explicit(monkeypatch):
    monkeypatch.setattr(settings, "MODEL_PROVIDER", "fake")
    gateway = ModelGateway()
    assert gateway.runtime_status["test_model_enabled"] is True
    assert gateway.runtime_status["real_model_ready"] is False


@pytest.mark.asyncio
async def test_missing_real_provider_fails_loudly(monkeypatch):
    monkeypatch.setattr(settings, "MODEL_PROVIDER", "auto")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "")
    gateway = ModelGateway()
    with pytest.raises(ModelProviderUnavailableError, match="没有可用的真实大模型"):
        await gateway.chat(model="gpt-4o-mini", messages=[{"role": "user", "content": "hi"}])


@pytest.fixture
def cloudbase_settings(monkeypatch):
    monkeypatch.setattr(settings, "MODEL_PROVIDER", "cloudbase")
    monkeypatch.setattr(settings, "CLOUDBASE_ENV_ID", "fixture-env")
    monkeypatch.setattr(settings, "CLOUDBASE_API_KEY", SecretStr("fixture-cloudbase-key"))
    monkeypatch.setattr(settings, "CLOUDBASE_MODEL", "deepseek-v4-flash")
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "fixture-legacy-key")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "fixture-openai-key")
    return settings


@pytest.mark.parametrize("field,value", [
    ("CLOUDBASE_ENV_ID", "untrusted.test/other-host"),
    ("CLOUDBASE_API_KEY", SecretStr("")),
    ("CLOUDBASE_MODEL", " "),
])
@pytest.mark.asyncio
async def test_cloudbase_with_invalid_settings_has_no_fallback(monkeypatch, cloudbase_settings, field, value):
    monkeypatch.setattr(cloudbase_settings, field, value)
    gateway = ModelGateway()
    assert gateway.runtime_status["available_providers"] == []
    assert gateway.runtime_status["real_model_ready"] is False
    with pytest.raises(ModelProviderUnavailableError):
        await gateway.chat(messages=[{"role": "user", "content": "你好"}])


@pytest.mark.parametrize("model,reasoning_effort", [("deepseek-v4-flash", None), ("hy4-flash", "high")])
@pytest.mark.asyncio
async def test_cloudbase_chat_and_stream_use_configured_endpoint_and_model(
    monkeypatch, cloudbase_settings, model, reasoning_effort
):
    monkeypatch.setattr(cloudbase_settings, "CLOUDBASE_MODEL", model)
    messages = [{"role": "user", "content": "你好"}]
    metadata = {"id": "fixture-completion", "created": 1, "model": model}
    requests = []

    def mock_cloudbase(request):
        assert request.method == "POST"
        assert str(request.url) == "https://fixture-env.api.tcloudbasegateway.com/v1/ai/cloudbase/chat/completions"
        assert request.headers["Authorization"] == "Bearer fixture-cloudbase-key"
        payload = json.loads(request.content)
        assert payload["model"] == metadata["model"]
        assert payload["messages"] == messages
        assert "thinking" not in payload
        assert payload.get("reasoning_effort") == reasoning_effort
        requests.append(bool(payload.get("stream")))

        if payload.get("stream"):
            chunk = {
                **metadata,
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {"content": "你好"}, "finish_reason": "stop"}],
            }
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")
        return httpx.Response(200, json={
            **metadata,
            "object": "chat.completion",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "你好"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(mock_cloudbase)) as client:
        monkeypatch.setattr("app.ai.providers.openai_compatible.AsyncOpenAI",
                            lambda **options: AsyncOpenAI(**options, http_client=client))
        gateway = ModelGateway()
        assert gateway.runtime_status["available_providers"] == ["cloudbase"]
        assert gateway.runtime_status["default_model"] == metadata["model"]
        assert gateway.runtime_status["reasoning_effort"] == reasoning_effort
        assert gateway.runtime_status["real_model_ready"] is True

        reply = await gateway.chat(messages=messages)
        assert (reply.provider, reply.content, reply.usage.total_tokens) == ("CloudBase", "你好", 5)
        chunks = [chunk async for chunk in gateway.stream(model="deepseek-legacy", messages=messages)]
        assert [chunk.text for chunk in chunks] == ["你好"]

    assert requests == [False, True]


@pytest.mark.asyncio
async def test_hy4_thinking_override_is_scoped_to_one_request(monkeypatch, cloudbase_settings):
    monkeypatch.setattr(cloudbase_settings, "CLOUDBASE_MODEL", "hy4-flash")
    seen = {}

    def respond(request):
        body = json.loads(request.content)
        seen[body["max_tokens"]] = body
        return httpx.Response(200, json={
            "id": "fixture", "created": 1, "model": body["model"], "object": "chat.completion",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "结果"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("app.ai.providers.openai_compatible.AsyncOpenAI",
                            lambda **options: AsyncOpenAI(**options, http_client=client))
        gateway = ModelGateway()
        message = [{"role": "user", "content": "只回复结果"}]
        await asyncio.gather(
            gateway.chat(messages=message, max_tokens=12000),
            gateway.chat(messages=message, max_tokens=1200, disable_thinking=True),
        )
        assert gateway.runtime_status["reasoning_effort"] == "high"
        assert seen[12000]["reasoning_effort"] == "high"
        assert "thinking" not in seen[12000]
        assert seen[1200]["thinking"] == {"type": "disabled"}
        assert "reasoning_effort" not in seen[1200]
