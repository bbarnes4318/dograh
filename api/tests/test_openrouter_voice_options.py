"""OpenRouter routing and SDK payload regression tests (no network)."""

from types import SimpleNamespace

import pytest

from api.services.configuration.registry import OpenRouterLLMConfiguration
from api.services.pipecat.openrouter_options import (
    DEEPSEEK_VOICE_MODEL,
    build_openrouter_options,
)
from api.services.pipecat.service_factory import create_llm_service


def test_deepseek_voice_defaults():
    options = build_openrouter_options(DEEPSEEK_VOICE_MODEL)
    body = options.extra["extra_body"]
    assert body["reasoning"] == {"enabled": False}
    assert body["provider"] == {
        "sort": "latency",
        "data_collection": "deny",
        "zdr": True,
        "allow_fallbacks": True,
        "require_parameters": True,
    }
    assert "models" not in body
    assert options.timeout_seconds == 12


def test_other_existing_models_keep_their_defaults():
    options = build_openrouter_options("openai/gpt-4.1")
    assert options.extra == {}
    assert options.timeout_seconds == 0


def test_custom_options():
    config = OpenRouterLLMConfiguration(
        api_key="test-key",
        model=DEEPSEEK_VOICE_MODEL,
        reasoning_mode="low",
        routing_sort="price",
        provider_order="together, baseten, together",
        provider_only="together, baseten",
        fallback_models="openai/gpt-4.1-mini",
        max_output_tokens=256,
        request_timeout_seconds=8,
        allow_provider_fallbacks=False,
    )
    options = build_openrouter_options(config.model, config)
    body = options.extra["extra_body"]
    assert body["reasoning"] == {"effort": "low"}
    assert body["provider"]["order"] == ["together", "baseten"]
    assert body["provider"]["only"] == ["together", "baseten"]
    assert body["provider"]["allow_fallbacks"] is False
    assert body["provider"]["sort"] == "price"
    assert body["models"] == [DEEPSEEK_VOICE_MODEL, "openai/gpt-4.1-mini"]
    assert options.extra["max_tokens"] == 256
    assert options.timeout_seconds == 8


@pytest.mark.parametrize(
    "kwargs",
    [
        {"request_timeout_seconds": -1},
        {"max_output_tokens": 1.5},
        {"reasoning_mode": "turbo"},
    ],
)
def test_invalid_options(kwargs):
    with pytest.raises(ValueError):
        OpenRouterLLMConfiguration(api_key="test-key", **kwargs)


def test_factory_wires_settings_to_sdk():
    config = OpenRouterLLMConfiguration(api_key="test-key", model=DEEPSEEK_VOICE_MODEL)
    service = create_llm_service(SimpleNamespace(llm=config))
    params = service.build_chat_completion_params({"messages": []})
    assert params["model"] == DEEPSEEK_VOICE_MODEL
    assert params["extra_body"]["provider"]["zdr"] is True
    assert params["extra_body"]["reasoning"] == {"enabled": False}
    assert service._client.max_retries == 0


def test_legacy_factory_retains_model():
    config = OpenRouterLLMConfiguration(api_key="test-key", model="openai/gpt-4.1")
    service = create_llm_service(SimpleNamespace(llm=config))
    params = service.build_chat_completion_params({"messages": []})
    assert params["model"] == config.model
    assert "extra_body" not in params
