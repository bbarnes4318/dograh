"""OpenRouter request options for the existing voice runtime."""

from dataclasses import dataclass
from typing import Any

from api.services.configuration.registry import OpenRouterLLMConfiguration

DEEPSEEK_VOICE_MODEL = "deepseek/deepseek-v4.1-flash"


@dataclass(frozen=True)
class OpenRouterOptions:
    extra: dict[str, Any]
    timeout_seconds: float


def _csv(value: str) -> list[str]:
    return list(
        dict.fromkeys(part.strip() for part in value.split(",") if part.strip())
    )


def build_openrouter_options(
    model: str, config: OpenRouterLLMConfiguration | None = None
) -> OpenRouterOptions:
    config = config or OpenRouterLLMConfiguration(api_key="", model=model)
    deepseek = model == DEEPSEEK_VOICE_MODEL
    body: dict[str, Any] = {}
    provider: dict[str, Any] = {}
    reasoning = config.reasoning_mode
    if reasoning == "auto" and deepseek:
        reasoning = "disabled"
    if reasoning == "disabled":
        body["reasoning"] = {"enabled": False}
    elif reasoning != "auto":
        body["reasoning"] = {"effort": reasoning}

    sort = config.routing_sort
    if sort == "auto" and deepseek:
        sort = "latency"
    if sort != "auto":
        provider["sort"] = sort
    order = _csv(config.provider_order)
    only = _csv(config.provider_only)
    if order:
        provider["order"] = order
    if only:
        provider["only"] = only
    if config.privacy_mode == "strict" or (config.privacy_mode == "auto" and deepseek):
        provider.update({"data_collection": "deny", "zdr": True})
    if provider or not config.allow_provider_fallbacks or body:
        provider["allow_fallbacks"] = config.allow_provider_fallbacks
        provider["require_parameters"] = True
        body["provider"] = provider

    models = [m for m in _csv(config.fallback_models) if m != model]
    if models:
        body["models"] = [model, *models]
    extra = {"extra_body": body} if body else {}
    if config.max_output_tokens:
        extra["max_tokens"] = int(config.max_output_tokens)
    timeout = config.request_timeout_seconds or (12.0 if deepseek else 0.0)
    return OpenRouterOptions(extra=extra, timeout_seconds=timeout)
