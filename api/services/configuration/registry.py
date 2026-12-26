import random
from enum import Enum, auto
from typing import Annotated, Dict, Literal, Type, TypeVar, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from api.services.configuration.assemblyai import (
    ASSEMBLYAI_DEFAULT_MODE,
    ASSEMBLYAI_DEFAULT_MODEL,
    ASSEMBLYAI_ENCODINGS,
    ASSEMBLYAI_MODES,
    ASSEMBLYAI_STT_LANGUAGES,
    ASSEMBLYAI_STT_MODELS,
    ASSEMBLYAI_TURN_DETECTION_OPTIONS,
    ASSEMBLYAI_VOICE_FOCUS_OPTIONS,
    upgrade_assemblyai_model,
)
from api.services.configuration.options import (
    AZURE_EMBEDDING_MODELS,
    AZURE_MODELS,
    AZURE_REALTIME_API_VERSIONS,
    AZURE_REALTIME_MODELS,
    AZURE_REALTIME_VOICES,
    AZURE_SPEECH_REGIONS,
    AZURE_SPEECH_STT_LANGUAGES,
    AZURE_SPEECH_TTS_LANGUAGES,
    AZURE_SPEECH_TTS_VOICES,
    CARTESIA_INK_2_STT_LANGUAGES,
    CARTESIA_INK_WHISPER_STT_LANGUAGES,
    CARTESIA_STT_LANGUAGES,
    CARTESIA_STT_MODELS,
    DEEPGRAM_FLUX_MULTILINGUAL_LANGUAGE_OPTIONS,
    DEEPGRAM_FLUX_MULTILINGUAL_LANGUAGES,
    DEEPGRAM_LANGUAGES,
    DEEPGRAM_STT_MODELS,
    ELEVENLABS_STT_LANGUAGES,
    ELEVENLABS_STT_MODELS,
    GLADIA_STT_LANGUAGES,
    GLADIA_STT_MODELS,
    GOOGLE_MODELS,
    GOOGLE_REALTIME_LANGUAGES,
    GOOGLE_REALTIME_MODELS,
    GOOGLE_REALTIME_VOICES,
    GOOGLE_STT_LANGUAGES,
    GOOGLE_STT_MODELS,
    GOOGLE_TTS_LANGUAGES,
    GOOGLE_TTS_MODELS,
    GOOGLE_TTS_VOICES,
    GOOGLE_VERTEX_REALTIME_LANGUAGES,
    GOOGLE_VERTEX_REALTIME_MODELS,
    GOOGLE_VERTEX_REALTIME_VOICES,
    SARVAM_LANGUAGES,
    SARVAM_LLM_MODELS,
    SARVAM_STT_LANGUAGES_V3,
    SARVAM_STT_LANGUAGES_V25,
    SARVAM_STT_MODELS,
    SARVAM_TTS_MODELS,
    SARVAM_V2_VOICES,
    SARVAM_V3_VOICES,
    SMALLEST_TTS_LANGUAGES,
    SMALLEST_TTS_MODELS,
    SMALLEST_TTS_PRO_VOICES,
    SMALLEST_TTS_VOICES,
    SPEECHMATICS_STT_LANGUAGES,
)
from api.services.configuration.options.google import GOOGLE_VERTEX_MODELS
from api.services.configuration.options.openai import (
    OPENAI_LIVE_DEFAULT_MODEL,
    OPENAI_LIVE_DEFAULT_VOICE,
    OPENAI_LIVE_MODELS,
    OPENAI_LIVE_VOICE_CATALOG,
    OPENAI_LIVE_VOICES,
    OPENAI_REALTIME_DEFAULT_MODEL,
    OPENAI_REALTIME_DEFAULT_VOICE,
    OPENAI_REALTIME_MODELS,
    OPENAI_REALTIME_VOICE_CATALOG,
    OPENAI_REALTIME_VOICES,
    OPENAI_TTS_DEFAULT_MODEL,
    OPENAI_TTS_DEFAULT_VOICE,
    OPENAI_TTS_MODELS,
    OPENAI_TTS_VOICE_CATALOG,
    OPENAI_TTS_VOICES,
    VOICE_INSTRUCTIONS_DESCRIPTION,
    VOICE_TYPE_BUILTIN,
    VOICE_TYPE_CUSTOM,
    validate_openai_voice,
)
from api.services.voice_routing.blocked_voices import (
    DEFAULT_FISH_VOICE,
    is_blocked_fish_voice,
)


class ServiceType(Enum):
    LLM = auto()
    TTS = auto()
    STT = auto()
    EMBEDDINGS = auto()
    REALTIME = auto()


class ServiceProviders(str, Enum):
    OPENAI = "openai"
    DEEPGRAM = "deepgram"
    GROQ = "groq"
    OPENROUTER = "openrouter"
    INCEPTION = "inception"
    INWORLD = "inworld"
    CARTESIA = "cartesia"
    # NEUPHONIC = "neuphonic"
    ELEVENLABS = "elevenlabs"
    GOOGLE = "google"
    AZURE = "azure"
    AZURE_SPEECH = "azure_speech"
    DOGRAH = "dograh"
    SARVAM = "sarvam"
    SPEECHMATICS = "speechmatics"
    CAMB = "camb"
    AWS_BEDROCK = "aws_bedrock"
    SPEACHES = "speaches"
    HUGGINGFACE = "huggingface"
    ASSEMBLYAI = "assemblyai"
    GLADIA = "gladia"
    RIME = "rime"
    MINIMAX = "minimax"
    GOOGLE_VERTEX = "google_vertex"
    OPENAI_REALTIME = "openai_realtime"
    OPENAI_LIVE = "openai_live"
    GROK_REALTIME = "grok_realtime"
    ULTRAVOX_REALTIME = "ultravox_realtime"
    GOOGLE_REALTIME = "google_realtime"
    GOOGLE_VERTEX_REALTIME = "google_vertex_realtime"
    AZURE_REALTIME = "azure_realtime"
    SMALLEST = "smallest"
    XAI = "xai"
    LMNT = "lmnt"
    FISH = "fish"  # HOPWHISTLE_FISH_TTS_V1
    HOPVOICE = "hopvoice"
    HOPSTT = "hopstt"


class BaseServiceConfiguration(BaseModel):
    provider: Literal[
        ServiceProviders.OPENAI,
        ServiceProviders.DEEPGRAM,
        ServiceProviders.GROQ,
        ServiceProviders.OPENROUTER,
        ServiceProviders.INCEPTION,
        ServiceProviders.INWORLD,
        ServiceProviders.ELEVENLABS,
        ServiceProviders.GOOGLE,
        ServiceProviders.AZURE,
        ServiceProviders.AZURE_SPEECH,
        ServiceProviders.DOGRAH,
        ServiceProviders.AWS_BEDROCK,
        ServiceProviders.SPEACHES,
        ServiceProviders.HUGGINGFACE,
        ServiceProviders.ASSEMBLYAI,
        ServiceProviders.GLADIA,
        ServiceProviders.RIME,
        ServiceProviders.MINIMAX,
        ServiceProviders.GOOGLE_VERTEX,
        ServiceProviders.OPENAI_REALTIME,
        ServiceProviders.OPENAI_LIVE,
        ServiceProviders.GROK_REALTIME,
        ServiceProviders.ULTRAVOX_REALTIME,
        ServiceProviders.GOOGLE_REALTIME,
        ServiceProviders.GOOGLE_VERTEX_REALTIME,
        ServiceProviders.AZURE_REALTIME,
        ServiceProviders.SARVAM,
        ServiceProviders.SMALLEST,
        ServiceProviders.XAI,
        ServiceProviders.LMNT,
        ServiceProviders.FISH,  # HOPWHISTLE_FISH_TTS_V1
        ServiceProviders.HOPVOICE,
        ServiceProviders.HOPSTT,
    ]
    api_key: str | list[str]

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, v):
        if v is None:
            return v
        if isinstance(v, list) and len(v) == 0:
            raise ValueError("api_key list must not be empty")
        return v

    def __getattribute__(self, name: str):
        if name == "api_key":
            value = super().__getattribute__(name)
            if value is None:
                return value
            if isinstance(value, list):
                return random.choice(value)
            return value
        return super().__getattribute__(name)

    def get_all_api_keys(self) -> list[str]:
        """Get all API keys as a list (bypasses random selection)."""
        value = super().__getattribute__("api_key")
        if value is None:
            return []
        if isinstance(value, list):
            return list(value)
        return [value]


class BaseLLMConfiguration(BaseServiceConfiguration):
    model: str


class BaseTTSConfiguration(BaseServiceConfiguration):
    model: str


class BaseSTTConfiguration(BaseServiceConfiguration):
    model: str


class BaseEmbeddingsConfiguration(BaseServiceConfiguration):
    model: str


# Unified registry for all service types
REGISTRY: Dict[ServiceType, Dict[str, Type[BaseServiceConfiguration]]] = {
    ServiceType.LLM: {},
    ServiceType.TTS: {},
    ServiceType.STT: {},
    ServiceType.EMBEDDINGS: {},
    ServiceType.REALTIME: {},
}

T = TypeVar("T", bound=BaseServiceConfiguration)


def register_service(service_type: ServiceType):
    """Generic decorator for registering service configurations"""

    def decorator(cls: Type[T]) -> Type[T]:
        # Get provider from class attributes or field defaults
        provider = getattr(cls, "provider", None)
        if provider is None:
            # Try to get from model fields
            provider = cls.model_fields.get("provider", None)
            if provider is not None:
                provider = provider.default
        if provider is None:
            raise ValueError(f"Provider not specified for {cls.__name__}")

        REGISTRY[service_type][provider] = cls
        return cls

    return decorator


# Convenience decorators
def register_llm(cls: Type[BaseLLMConfiguration]):
    return register_service(ServiceType.LLM)(cls)


def register_tts(cls: Type[BaseTTSConfiguration]):
    return register_service(ServiceType.TTS)(cls)


def register_stt(cls: Type[BaseSTTConfiguration]):
    return register_service(ServiceType.STT)(cls)


def register_embeddings(cls: Type[BaseEmbeddingsConfiguration]):
    return register_service(ServiceType.EMBEDDINGS)(cls)


def provider_model_config(
    title: str,
    *,
    description: str | None = None,
    provider_docs_url: str | None = None,
) -> ConfigDict:
    json_schema_extra: dict[str, str] = {}
    if description is not None:
        json_schema_extra["description"] = description
    if provider_docs_url is not None:
        json_schema_extra["provider_docs_url"] = provider_docs_url
    if json_schema_extra:
        return ConfigDict(title=title, json_schema_extra=json_schema_extra)
    return ConfigDict(title=title)


###################################################### LLM ########################################################################

# Suggested models for each provider (used for UI dropdown)
OPENAI_PROVIDER_MODEL_CONFIG = provider_model_config("OpenAI")
GOOGLE_PROVIDER_MODEL_CONFIG = provider_model_config("Google")
GROQ_PROVIDER_MODEL_CONFIG = provider_model_config("Groq")
OPENROUTER_PROVIDER_MODEL_CONFIG = provider_model_config("Open Router")
INCEPTION_PROVIDER_MODEL_CONFIG = provider_model_config(
    "Inception",
    description=(
        "Inception Mercury diffusion LLMs. Mercury 3 decodes tokens in "
        "parallel for very low time-to-first-token, and exposes a "
        "reasoning effort knob to trade latency against depth. Mercury "
        "Voice is tuned for voice agents (enterprise access from Inception) "
        "and accepts only low, medium or high reasoning effort."
    ),
    provider_docs_url="https://docs.inceptionlabs.ai/",
)
AZURE_OPENAI_PROVIDER_MODEL_CONFIG = provider_model_config("Azure OpenAI")
DOGRAH_PROVIDER_MODEL_CONFIG = provider_model_config("Dograh")
AWS_BEDROCK_PROVIDER_MODEL_CONFIG = provider_model_config("AWS Bedrock")
GOOGLE_VERTEX_PROVIDER_MODEL_CONFIG = provider_model_config("Google Vertex")
OPENAI_REALTIME_PROVIDER_MODEL_CONFIG = provider_model_config("OpenAI Realtime")
OPENAI_LIVE_PROVIDER_MODEL_CONFIG = provider_model_config(
    "OpenAI GPT-Live",
    description=(
        "OpenAI GPT-Live — full-duplex conversational voice. GPT-Live handles "
        "listening, speaking and interruptions; your workflow engine stays "
        "authoritative for tools and business logic via client delegation."
    ),
    provider_docs_url="https://platform.openai.com/docs/guides/realtime",
)
GROK_REALTIME_PROVIDER_MODEL_CONFIG = provider_model_config("Grok Realtime")
ULTRAVOX_REALTIME_PROVIDER_MODEL_CONFIG = provider_model_config("Ultravox Realtime")
GOOGLE_REALTIME_PROVIDER_MODEL_CONFIG = provider_model_config("Google Realtime")
GOOGLE_VERTEX_REALTIME_PROVIDER_MODEL_CONFIG = provider_model_config(
    "Google Vertex Realtime"
)
DEEPGRAM_PROVIDER_MODEL_CONFIG = provider_model_config("Deepgram")
ELEVENLABS_PROVIDER_MODEL_CONFIG = provider_model_config("ElevenLabs")
CARTESIA_PROVIDER_MODEL_CONFIG = provider_model_config("Cartesia")
XAI_PROVIDER_MODEL_CONFIG = provider_model_config("xAI")
LMNT_PROVIDER_MODEL_CONFIG = provider_model_config("LMNT")
HOPVOICE_PROVIDER_MODEL_CONFIG = provider_model_config(
    "Hopvoice",
    description=(
        "Hopwhistle first-party persistent-streaming neural TTS. Requires the "
        "Hopvoice GPU sidecar and HOPVOICE_ENABLED=true on the AI Voice runtime."
    ),
)
HOPSTT_PROVIDER_MODEL_CONFIG = provider_model_config(
    "HopSTT",
    description=(
        "Hopwhistle self-hosted streaming speech-to-text. Requires the HopSTT "
        "GPU service and HOPSTT_ENABLED=true on the AI Voice runtime."
    ),
)
INWORLD_PROVIDER_MODEL_CONFIG = provider_model_config(
    "Inworld",
    description=(
        "Inworld AI streaming text-to-speech with built-in and cloned voices. "
        "Defaults to the Ashley system voice on inworld-tts-2."
    ),
    provider_docs_url="https://docs.inworld.ai/tts/tts",
)
SARVAM_PROVIDER_MODEL_CONFIG = provider_model_config("Sarvam")
CAMB_PROVIDER_MODEL_CONFIG = provider_model_config("Camb.ai")
RIME_PROVIDER_MODEL_CONFIG = provider_model_config("Rime")
GOOGLE_CLOUD_PROVIDER_MODEL_CONFIG = provider_model_config("Google Cloud")
SPEECHMATICS_PROVIDER_MODEL_CONFIG = provider_model_config("Speechmatics")
ASSEMBLYAI_PROVIDER_MODEL_CONFIG = provider_model_config("AssemblyAI")
GLADIA_PROVIDER_MODEL_CONFIG = provider_model_config("Gladia")
SPEACHES_PROVIDER_MODEL_CONFIG = provider_model_config(
    "Local Models (Speaches)",
    description=(
        "Self-hosted OpenAI-compatible local models. See the Speaches project "
        "for setup and supported backends."
    ),
    provider_docs_url="https://github.com/speaches-ai/speaches",
)
HUGGINGFACE_PROVIDER_MODEL_CONFIG = provider_model_config(
    "Hugging Face",
    description="Hosted Hugging Face Inference Providers API for usage-based inference.",
    provider_docs_url="https://huggingface.co/docs/inference-providers/en/index",
)
AZURE_SPEECH_PROVIDER_MODEL_CONFIG = provider_model_config(
    "Azure Speech Services",
    description="Azure Cognitive Services Speech — TTS and STT via the Azure Speech SDK.",
    provider_docs_url="https://learn.microsoft.com/en-us/azure/ai-services/speech-service/",
)
AZURE_REALTIME_PROVIDER_MODEL_CONFIG = provider_model_config(
    "Azure OpenAI Realtime",
    description="Azure OpenAI Realtime API — low-latency speech-to-speech conversations.",
    provider_docs_url="https://learn.microsoft.com/en-us/azure/ai-services/openai/how-to/realtime-audio-quickstart",
)

OPENAI_MODELS = [
    "gpt-4.1",
    "gpt-4.1-mini",
    "gpt-4.1-nano",
    "gpt-5",
    "gpt-5-mini",
    "gpt-5-nano",
    "gpt-3.5-turbo",
]

GROQ_MODELS = [
    "llama-3.3-70b-versatile",
    "deepseek-r1-distill-llama-70b",
    "qwen-qwq-32b",
    "meta-llama/llama-4-scout-17b-16e-instruct",
    "meta-llama/llama-4-maverick-17b-128e-instruct",
    "gemma2-9b-it",
    "llama-3.1-8b-instant",
    "openai/gpt-oss-120b",
]
OPENROUTER_MODELS = [
    "deepseek/deepseek-v4.1-flash",
    "openai/gpt-4.1",
    "openai/gpt-4.1-mini",
    "anthropic/claude-sonnet-4",
    "google/gemini-2.5-flash",
    "meta-llama/llama-3.3-70b-instruct",
    "deepseek/deepseek-chat-v3-0324",
]
# Mercury Voice: tuned for low-latency voice agents (128K context, tool
# calling, structured outputs). Enterprise-only; Inception enables it per
# account. TODO: confirm with Inception -- the public docs do not publish the
# model ID, so this is a placeholder until Inception confirms the exact string.
# Users can type the confirmed ID in the model field (custom input is allowed);
# any Inception model ID containing "voice" gets Voice's effort limits.
INCEPTION_VOICE_MODEL = "mercury-voice"
INCEPTION_MODELS = [
    "mercury-3",
    INCEPTION_VOICE_MODEL,
]
INCEPTION_DEFAULT_MODEL = "mercury-3"
# Inception retires these on 2026-11-15; stored configs that still name them
# are upgraded to Mercury 3 at service creation.
INCEPTION_RETIRED_MODELS = {"mercury-2", "mercury-2.5"}
INCEPTION_DEFAULT_BASE_URL = "https://api.inceptionlabs.ai/v1"
# Inception's diffusion models expose a reasoning-effort knob instead of a
# separate "thinking" model tier. "instant" is the lowest latency; "high"
# spends the most decoding budget on reasoning.
INCEPTION_DEFAULT_REASONING_EFFORT = "low"
INCEPTION_REASONING_EFFORTS = ("instant", "low", "medium", "high")
# Mercury Voice has no "instant" tier.
INCEPTION_VOICE_REASONING_EFFORTS = ("low", "medium", "high")
# Mercury 3 and Mercury Voice only accept temperatures from 0.5 to 1.0.
INCEPTION_MIN_TEMPERATURE = 0.5


def is_inception_voice_model(model: str | None) -> bool:
    """True for Mercury Voice, whatever exact ID Inception gives it."""
    return bool(model) and (model == INCEPTION_VOICE_MODEL or "voice" in model.lower())


def inception_reasoning_efforts(model: str | None) -> tuple[str, ...]:
    """The reasoning_effort values the given Inception model accepts."""
    if is_inception_voice_model(model):
        return INCEPTION_VOICE_REASONING_EFFORTS
    return INCEPTION_REASONING_EFFORTS


DOGRAH_LLM_MODELS = ["default", "accurate", "fast", "lite", "zen"]
AWS_BEDROCK_MODELS = [
    "us.amazon.nova-pro-v1:0",
    "us.amazon.nova-lite-v1:0",
    "us.amazon.nova-micro-v1:0",
    "us.anthropic.claude-sonnet-4-20250514-v1:0",
    "us.anthropic.claude-3-5-sonnet-20241022-v2:0",
    "us.anthropic.claude-haiku-4-5-20251001-v1:0",
]


@register_llm
class OpenAILLMService(BaseLLMConfiguration):
    model_config = OPENAI_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.OPENAI] = ServiceProviders.OPENAI
    model: str = Field(
        default="gpt-4.1",
        description="OpenAI chat model to use.",
        json_schema_extra={"examples": OPENAI_MODELS, "allow_custom_input": True},
    )
    base_url: str = Field(
        default="https://api.openai.com/v1",
        description="Override only if using an OpenAI-compatible API (e.g. local LLM, proxy).",
    )


@register_llm
class GoogleLLMService(BaseLLMConfiguration):
    model_config = GOOGLE_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.GOOGLE] = ServiceProviders.GOOGLE
    model: str = Field(
        default="gemini-2.5-flash",
        description="Gemini model on Google AI Studio (not Vertex).",
        json_schema_extra={"examples": GOOGLE_MODELS, "allow_custom_input": True},
    )


@register_llm
class GoogleVertexLLMConfiguration(BaseLLMConfiguration):
    model_config = GOOGLE_VERTEX_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.GOOGLE_VERTEX] = ServiceProviders.GOOGLE_VERTEX
    model: str = Field(
        default="gemini-2.5-flash",
        description="Gemini model on Vertex AI.",
        json_schema_extra={
            "examples": GOOGLE_VERTEX_MODELS,
            "allow_custom_input": True,
        },
    )
    project_id: str = Field(description="Google Cloud project ID for Vertex AI.")
    location: str = Field(
        default="global",
        description="GCP region for the Vertex AI endpoint (e.g. 'global').",
    )
    credentials: str | None = Field(
        default=None,
        description=(
            "Paste the entire service-account JSON file contents. If omitted, "
            "falls back to Application Default Credentials (ADC)."
        ),
        json_schema_extra={"multiline": True},
    )
    api_key: str | list[str] | None = Field(
        default=None,
        description=(
            "Not used for Vertex AI — authentication is via the service account "
            "in `credentials` (or ADC). Leave blank."
        ),
    )


@register_llm
class GroqLLMService(BaseLLMConfiguration):
    model_config = GROQ_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.GROQ] = ServiceProviders.GROQ
    model: str = Field(
        default="llama-3.3-70b-versatile",
        description="Groq-hosted model identifier.",
        json_schema_extra={"examples": GROQ_MODELS, "allow_custom_input": True},
    )


@register_llm
class OpenRouterLLMConfiguration(BaseLLMConfiguration):
    model_config = OPENROUTER_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.OPENROUTER] = ServiceProviders.OPENROUTER
    model: str = Field(
        default="openai/gpt-4.1",
        description="OpenRouter model slug in 'vendor/model' form.",
        json_schema_extra={"examples": OPENROUTER_MODELS, "allow_custom_input": True},
    )

    base_url: str = Field(
        default="https://openrouter.ai/api/v1",
        description="Override only if proxying OpenRouter through your own gateway.",
    )

    reasoning_mode: Literal["auto", "disabled", "low", "medium", "high"] = Field(
        default="auto",
        description="Auto disables reasoning for DeepSeek V4.1 Flash. Enabled modes require tool continuation testing.",
        json_schema_extra={"advanced": True},
    )
    routing_sort: Literal["auto", "latency", "throughput", "price"] = Field(
        default="auto",
        description="Auto prioritizes latency for DeepSeek V4.1 Flash.",
        json_schema_extra={"advanced": True},
    )
    provider_order: str = Field(
        default="",
        description="Comma-separated preferred OpenRouter provider slugs.",
        json_schema_extra={"advanced": True},
    )
    provider_only: str = Field(
        default="",
        description="Comma-separated allowlist of approved provider slugs.",
        json_schema_extra={"advanced": True},
    )
    allow_provider_fallbacks: bool = Field(
        default=True,
        description="Allow OpenRouter to retry eligible providers.",
        json_schema_extra={"advanced": True},
    )
    privacy_mode: Literal["auto", "strict", "account"] = Field(
        default="auto",
        description="Auto requires zero data retention for DeepSeek V4.1 Flash.",
        json_schema_extra={"advanced": True},
    )
    fallback_models: str = Field(
        default="",
        description="Comma-separated explicitly approved fallback model IDs.",
        json_schema_extra={"advanced": True},
    )
    request_timeout_seconds: float = Field(
        default=0,
        ge=0,
        le=120,
        description="SDK timeout; zero uses 12 seconds for DeepSeek or existing SDK default.",
        json_schema_extra={"advanced": True},
    )
    max_output_tokens: float = Field(
        default=0,
        ge=0,
        le=32768,
        description="Optional output token limit; zero keeps existing default.",
        json_schema_extra={"advanced": True},
    )

    @field_validator("max_output_tokens")
    @classmethod
    def validate_output_tokens(cls, value: float) -> float:
        if not value.is_integer():
            raise ValueError("Output token limit must be a whole number")
        return value


@register_llm
class InceptionLLMConfiguration(BaseLLMConfiguration):
    model_config = INCEPTION_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.INCEPTION] = ServiceProviders.INCEPTION
    model: str = Field(
        default=INCEPTION_DEFAULT_MODEL,
        description="Inception Mercury model identifier.",
        json_schema_extra={"examples": INCEPTION_MODELS, "allow_custom_input": True},
    )
    base_url: str = Field(
        default=INCEPTION_DEFAULT_BASE_URL,
        description="Override only if proxying Inception through your own gateway.",
    )
    reasoning_effort: Literal["instant", "low", "medium", "high"] = Field(
        default=INCEPTION_DEFAULT_REASONING_EFFORT,
        description=(
            "How much of the diffusion budget Mercury spends on reasoning. "
            "'instant' is fastest; raise it for harder turns at the cost of "
            "time-to-first-token. Mercury Voice does not offer 'instant'; "
            "use 'low' for the fastest Voice turns."
        ),
    )


@register_llm
class AzureLLMService(BaseLLMConfiguration):
    model_config = AZURE_OPENAI_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.AZURE] = ServiceProviders.AZURE
    model: str = Field(
        default="gpt-4.1-mini",
        description="Azure deployment name (not the upstream OpenAI model id).",
        json_schema_extra={"examples": AZURE_MODELS, "allow_custom_input": True},
    )

    endpoint: str = Field(
        description="Azure OpenAI resource endpoint (e.g. https://<resource>.openai.azure.com).",
    )


@register_llm
class DograhLLMService(BaseLLMConfiguration):
    model_config = DOGRAH_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.DOGRAH] = ServiceProviders.DOGRAH
    model: str = Field(
        default="default",
        description="Dograh-hosted model tier.",
        json_schema_extra={"examples": DOGRAH_LLM_MODELS, "allow_custom_input": True},
    )


@register_llm
class AWSBedrockLLMConfiguration(BaseLLMConfiguration):
    model_config = AWS_BEDROCK_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.AWS_BEDROCK] = ServiceProviders.AWS_BEDROCK
    model: str = Field(
        default="us.amazon.nova-pro-v1:0",
        description="Bedrock model ID — include the region inference-profile prefix (e.g. 'us.').",
        json_schema_extra={"examples": AWS_BEDROCK_MODELS, "allow_custom_input": True},
    )
    aws_access_key: str = Field(
        default="",
        description="AWS access key ID with bedrock:InvokeModel permission.",
    )
    aws_secret_key: str = Field(
        default="",
        description="AWS secret access key paired with the access key ID.",
    )
    aws_region: str = Field(
        default="us-east-1",
        description="AWS region where the Bedrock model is available.",
    )
    enable_prompt_caching: bool = Field(
        default=False,
        description=(
            "Send prompt cache points on the system prompt and tool schemas. "
            "Cuts time-to-first-token on models that support it, but Bedrock "
            "rejects cache points on models that do not — and a rejected "
            "request fails every turn of the call. Leave off unless you have "
            "confirmed your model accepts them."
        ),
    )
    api_key: str | list[str] | None = Field(
        default=None,
        description="Not used for Bedrock — authentication is via the AWS credentials above. Leave blank.",
    )


SPEACHES_LLM_MODELS = ["llama3", "mistral", "phi3", "qwen2", "gemma2", "deepseek-r1"]


@register_llm
class SpeachesLLMConfiguration(BaseLLMConfiguration):
    model_config = SPEACHES_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.SPEACHES] = ServiceProviders.SPEACHES
    model: str = Field(
        default="llama3",
        description="Model name as exposed by your OpenAI-compatible server.",
        json_schema_extra={
            "examples": SPEACHES_LLM_MODELS,
            "allow_custom_input": True,
        },
    )
    base_url: str = Field(
        default="http://localhost:11434/v1",
        description="OpenAI-compatible endpoint (Ollama, vLLM, etc.).",
    )
    api_key: str | list[str] | None = Field(
        default=None,
        description="Usually not required for self-hosted endpoints. Leave blank unless your server enforces one.",
    )


HUGGINGFACE_LLM_MODELS = [
    "openai/gpt-oss-120b:cerebras",
    "deepseek-ai/DeepSeek-R1:fastest",
    "Qwen/Qwen3-Coder-480B-A35B-Instruct:fastest",
]


@register_llm
class HuggingFaceLLMConfiguration(BaseLLMConfiguration):
    model_config = HUGGINGFACE_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.HUGGINGFACE] = ServiceProviders.HUGGINGFACE
    model: str = Field(
        default="openai/gpt-oss-120b:cerebras",
        description="Hugging Face chat-completion model identifier, optionally with provider suffix.",
        json_schema_extra={
            "examples": HUGGINGFACE_LLM_MODELS,
            "allow_custom_input": True,
        },
    )
    base_url: str = Field(
        default="https://router.huggingface.co/v1",
        description="Hugging Face OpenAI-compatible chat-completions router base URL.",
    )
    bill_to: str | None = Field(
        default=None,
        description="Optional Hugging Face organization or user to bill using X-HF-Bill-To.",
    )


MINIMAX_MODELS = [
    "MiniMax-M2.7",
    "MiniMax-M2.7-highspeed",
    "MiniMax-M3",
]


@register_llm
class MiniMaxLLMConfiguration(BaseLLMConfiguration):
    provider: Literal[ServiceProviders.MINIMAX] = ServiceProviders.MINIMAX
    model: str = Field(
        default="MiniMax-M2.7",
        description="MiniMax chat model.",
        json_schema_extra={"examples": MINIMAX_MODELS, "allow_custom_input": True},
    )
    base_url: str = Field(
        default="https://api.minimax.io/v1",
        description="MiniMax OpenAI-compatible API endpoint.",
    )
    temperature: float = Field(
        default=1.0,
        gt=0.0,
        le=2.0,
        description="Sampling temperature. MiniMax requires > 0.",
    )


@register_llm
class SarvamLLMConfiguration(BaseLLMConfiguration):
    model_config = SARVAM_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.SARVAM] = ServiceProviders.SARVAM
    model: str = Field(
        default="sarvam-30b",
        description=(
            "Sarvam chat model. Use sarvam-30b for low-latency voice agents; "
            "sarvam-105b for complex multi-step reasoning."
        ),
        json_schema_extra={"examples": SARVAM_LLM_MODELS, "allow_custom_input": True},
    )
    temperature: float = Field(
        default=0.5,
        ge=0.0,
        le=2.0,
        description=(
            "Sampling temperature. Sarvam recommends 0.5 for balanced "
            "conversational responses."
        ),
    )


# ISO 639-1 codes accepted by the Realtime API's input_audio_transcription.
# Not exhaustive — the field allows custom input.
OPENAI_REALTIME_LANGUAGES = [
    "en",
    "es",
    "pt",
    "fr",
    "de",
    "it",
    "hi",
    "ja",
    "ko",
    "zh",
]


def _openai_voice_fields_check(config, *, voices: tuple[str, ...], surface: str):
    validate_openai_voice(
        voice_type=config.voice_type,
        voice=config.voice,
        custom_voice_id=config.custom_voice_id,
        allowed_voices=voices,
        surface=surface,
    )
    return config


@register_service(ServiceType.REALTIME)
class OpenAIRealtimeLLMConfiguration(BaseLLMConfiguration):
    model_config = OPENAI_REALTIME_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.OPENAI_REALTIME] = (
        ServiceProviders.OPENAI_REALTIME
    )
    model: str = Field(
        default=OPENAI_REALTIME_DEFAULT_MODEL,
        description="OpenAI realtime (speech-to-speech) model.",
        json_schema_extra={
            "examples": list(OPENAI_REALTIME_MODELS),
            "allow_custom_input": True,
        },
    )
    voice_type: Literal["builtin", "custom"] = Field(
        default=VOICE_TYPE_BUILTIN,
        description="Built-in OpenAI voice, or a Custom OpenAI Voice ID.",
        json_schema_extra={"examples": [VOICE_TYPE_BUILTIN, VOICE_TYPE_CUSTOM]},
    )
    voice: str = Field(
        default=OPENAI_REALTIME_DEFAULT_VOICE,
        description="Voice the model speaks in. Marin and Cedar are recommended.",
        json_schema_extra={
            "examples": list(OPENAI_REALTIME_VOICES),
            "voice_catalog": OPENAI_REALTIME_VOICE_CATALOG,
            "show_when": {"voice_type": VOICE_TYPE_BUILTIN},
        },
    )
    custom_voice_id: str | None = Field(
        default=None,
        title="Voice ID",
        description=(
            "Custom OpenAI Voice ID (e.g. voice_123abc). Requires a project "
            "with Custom Voice access."
        ),
        json_schema_extra={"show_when": {"voice_type": VOICE_TYPE_CUSTOM}},
    )
    voice_instructions: str | None = Field(
        default=None,
        title="Voice Delivery Instructions",
        description=VOICE_INSTRUCTIONS_DESCRIPTION,
        json_schema_extra={"multiline": True},
    )
    language: str | None = Field(
        default=None,
        description=(
            "ISO 639-1 language code for input audio transcription (e.g. 'pt', 'es'). "
            "Improves transcription accuracy and latency. Leave unset to auto-detect."
        ),
        json_schema_extra={
            "examples": OPENAI_REALTIME_LANGUAGES,
            "allow_custom_input": True,
        },
    )

    def validate_voice_selection(self):
        return _openai_voice_fields_check(
            self, voices=OPENAI_REALTIME_VOICES, surface="Realtime"
        )

    @model_validator(mode="after")
    def _validate_voice(self):
        return self.validate_voice_selection()


@register_service(ServiceType.REALTIME)
class OpenAILiveLLMConfiguration(BaseLLMConfiguration):
    model_config = OPENAI_LIVE_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.OPENAI_LIVE] = ServiceProviders.OPENAI_LIVE
    model: str = Field(
        default=OPENAI_LIVE_DEFAULT_MODEL,
        description="OpenAI GPT-Live model.",
        json_schema_extra={
            "examples": list(OPENAI_LIVE_MODELS),
            "allow_custom_input": True,
        },
    )
    voice_type: Literal["builtin", "custom"] = Field(
        default=VOICE_TYPE_BUILTIN,
        description="Built-in GPT-Live voice, or a Custom OpenAI Voice ID.",
        json_schema_extra={"examples": [VOICE_TYPE_BUILTIN, VOICE_TYPE_CUSTOM]},
    )
    voice: str = Field(
        default=OPENAI_LIVE_DEFAULT_VOICE,
        description="GPT-Live voice. The voice is fixed for the duration of a call.",
        json_schema_extra={
            "examples": list(OPENAI_LIVE_VOICES),
            "voice_catalog": OPENAI_LIVE_VOICE_CATALOG,
            "show_when": {"voice_type": VOICE_TYPE_BUILTIN},
        },
    )
    custom_voice_id: str | None = Field(
        default=None,
        title="Voice ID",
        description=(
            "Custom OpenAI Voice ID (e.g. voice_123abc). Requires a project "
            "with Custom Voice access."
        ),
        json_schema_extra={"show_when": {"voice_type": VOICE_TYPE_CUSTOM}},
    )
    voice_instructions: str | None = Field(
        default=None,
        title="Voice Delivery Instructions",
        description=VOICE_INSTRUCTIONS_DESCRIPTION,
        json_schema_extra={"multiline": True},
    )
    backend_model: str = Field(
        default="gpt-4.1",
        description=(
            "OpenAI model that reasons for GPT-Live (workflow prompt + tool "
            "calls). Tool calls run in Dograh — the model never executes them."
        ),
        json_schema_extra={"examples": OPENAI_MODELS, "allow_custom_input": True},
    )

    def validate_voice_selection(self):
        return _openai_voice_fields_check(
            self, voices=OPENAI_LIVE_VOICES, surface="GPT-Live"
        )

    @model_validator(mode="after")
    def _validate_voice(self):
        return self.validate_voice_selection()


GROK_REALTIME_MODELS = ["grok-voice-think-fast-1.0"]
GROK_REALTIME_VOICES = ["ara", "rex", "sal", "eve", "leo"]
ULTRAVOX_REALTIME_MODELS = ["ultravox-v0.7", "fixie-ai/ultravox"]


@register_service(ServiceType.REALTIME)
class GrokRealtimeLLMConfiguration(BaseLLMConfiguration):
    model_config = GROK_REALTIME_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.GROK_REALTIME] = ServiceProviders.GROK_REALTIME
    model: str = Field(
        default="grok-voice-think-fast-1.0",
        description="Grok realtime voice-agent model.",
        json_schema_extra={
            "examples": GROK_REALTIME_MODELS,
            "allow_custom_input": True,
        },
    )
    voice: str = Field(
        default="ara",
        description="Voice the model speaks in.",
        json_schema_extra={
            "examples": GROK_REALTIME_VOICES,
            "allow_custom_input": True,
        },
    )


@register_service(ServiceType.REALTIME)
class UltravoxRealtimeLLMConfiguration(BaseLLMConfiguration):
    model_config = ULTRAVOX_REALTIME_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.ULTRAVOX_REALTIME] = (
        ServiceProviders.ULTRAVOX_REALTIME
    )
    model: str = Field(
        default="ultravox-v0.7",
        description="Ultravox realtime voice-agent model.",
        json_schema_extra={
            "examples": ULTRAVOX_REALTIME_MODELS,
            "allow_custom_input": True,
        },
    )
    voice: str = Field(
        default="Mark",
        description="Ultravox voice name or voice ID.",
    )


@register_service(ServiceType.REALTIME)
class GoogleRealtimeLLMConfiguration(BaseLLMConfiguration):
    model_config = GOOGLE_REALTIME_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.GOOGLE_REALTIME] = (
        ServiceProviders.GOOGLE_REALTIME
    )
    model: str = Field(
        default="gemini-3.1-flash-live-preview",
        description="Gemini Live model on Google AI Studio (not Vertex).",
        json_schema_extra={
            "examples": GOOGLE_REALTIME_MODELS,
            "allow_custom_input": True,
        },
    )
    voice: str = Field(
        default="Puck",
        description="Voice the model speaks in.",
        json_schema_extra={
            "examples": GOOGLE_REALTIME_VOICES,
            "allow_custom_input": True,
        },
    )
    language: str = Field(
        default="en",
        description="ISO 639-1 language code.",
        json_schema_extra={
            "examples": GOOGLE_REALTIME_LANGUAGES,
            "allow_custom_input": True,
        },
    )


@register_service(ServiceType.REALTIME)
class GoogleVertexRealtimeLLMConfiguration(BaseLLMConfiguration):
    model_config = GOOGLE_VERTEX_REALTIME_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.GOOGLE_VERTEX_REALTIME] = (
        ServiceProviders.GOOGLE_VERTEX_REALTIME
    )
    model: str = Field(
        default="google/gemini-live-2.5-flash-native-audio",
        description="Vertex AI publisher/model identifier.",
        json_schema_extra={
            "examples": GOOGLE_VERTEX_REALTIME_MODELS,
            "allow_custom_input": True,
        },
    )
    voice: str = Field(
        default="Charon",
        description="Voice the model speaks in.",
        json_schema_extra={
            "examples": GOOGLE_VERTEX_REALTIME_VOICES,
            "allow_custom_input": True,
        },
    )
    language: str = Field(
        default="en",
        description="BCP-47 language code (e.g. 'en-US').",
        json_schema_extra={
            "examples": GOOGLE_VERTEX_REALTIME_LANGUAGES,
            "allow_custom_input": True,
        },
    )
    project_id: str = Field(description="Google Cloud project ID for Vertex AI.")
    location: str = Field(
        default="global",
        description="GCP region for the Vertex AI endpoint (e.g. 'global').",
    )
    credentials: str | None = Field(
        default=None,
        description=(
            "Paste the entire service-account JSON file contents. If omitted, "
            "falls back to Application Default Credentials (ADC)."
        ),
        json_schema_extra={"multiline": True},
    )
    api_key: str | list[str] | None = Field(
        default=None,
        description=(
            "Not used for Vertex AI — authentication is via the service account "
            "in `credentials` (or ADC). Leave blank."
        ),
    )


@register_service(ServiceType.REALTIME)
class AzureRealtimeLLMConfiguration(BaseLLMConfiguration):
    model_config = AZURE_REALTIME_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.AZURE_REALTIME] = ServiceProviders.AZURE_REALTIME
    model: str = Field(
        default="gpt-realtime",
        description="Azure OpenAI realtime deployment name.",
        json_schema_extra={
            "examples": AZURE_REALTIME_MODELS,
            "allow_custom_input": True,
        },
    )
    endpoint: str = Field(
        description="Azure OpenAI resource endpoint (e.g. https://<resource>.openai.azure.com).",
    )
    voice: str = Field(
        default="alloy",
        description="Voice the model speaks in.",
        json_schema_extra={
            "examples": AZURE_REALTIME_VOICES,
            "allow_custom_input": True,
        },
    )
    api_version: str = Field(
        default="v1",
        description=(
            "Azure OpenAI Realtime protocol version. Use 'v1' for the GA API; "
            "date-based versions select the deprecated preview endpoint."
        ),
        json_schema_extra={
            "examples": AZURE_REALTIME_API_VERSIONS,
        },
    )


REALTIME_PROVIDERS = {
    ServiceProviders.OPENAI_REALTIME.value,
    ServiceProviders.OPENAI_LIVE.value,
    ServiceProviders.GROK_REALTIME.value,
    ServiceProviders.ULTRAVOX_REALTIME.value,
    ServiceProviders.GOOGLE_REALTIME.value,
    ServiceProviders.GOOGLE_VERTEX_REALTIME.value,
    ServiceProviders.AZURE_REALTIME.value,
}


LLMConfig = Annotated[
    Union[
        OpenAILLMService,
        GoogleVertexLLMConfiguration,
        GroqLLMService,
        OpenRouterLLMConfiguration,
        InceptionLLMConfiguration,
        GoogleLLMService,
        AzureLLMService,
        DograhLLMService,
        AWSBedrockLLMConfiguration,
        SpeachesLLMConfiguration,
        HuggingFaceLLMConfiguration,
        MiniMaxLLMConfiguration,
        SarvamLLMConfiguration,
    ],
    Field(discriminator="provider"),
]

RealtimeConfig = Annotated[
    Union[
        OpenAIRealtimeLLMConfiguration,
        OpenAILiveLLMConfiguration,
        GrokRealtimeLLMConfiguration,
        UltravoxRealtimeLLMConfiguration,
        GoogleRealtimeLLMConfiguration,
        GoogleVertexRealtimeLLMConfiguration,
        AzureRealtimeLLMConfiguration,
    ],
    Field(discriminator="provider"),
]

###################################################### TTS ########################################################################


@register_tts
class DeepgramTTSConfiguration(BaseServiceConfiguration):
    model_config = DEEPGRAM_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.DEEPGRAM] = ServiceProviders.DEEPGRAM
    voice: str = Field(
        default="aura-2-helena-en",
        description="Deepgram voice ID (model is inferred from the 'aura-N' prefix).",
    )

    @computed_field
    @property
    def model(self) -> str:
        # Deepgram model's name is inferred using the voice name.
        # It can either contain aura-2 or aura-1
        if "aura-2" in self.voice:
            return "aura-2"
        elif "aura-1" in self.voice:
            return "aura-1"
        else:
            # Default fallback
            return "aura-2"


ELEVENLABS_TTS_MODELS = ["eleven_flash_v2_5"]


@register_tts
class ElevenlabsTTSConfiguration(BaseServiceConfiguration):
    model_config = ELEVENLABS_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.ELEVENLABS] = ServiceProviders.ELEVENLABS
    voice: str = Field(
        default="21m00Tcm4TlvDq8ikWAM",
        description="ElevenLabs voice ID from your Voice Library.",
    )
    speed: float = Field(default=1.0, ge=0.1, le=2.0, description="Speed of the voice.")
    model: str = Field(
        default="eleven_flash_v2_5",
        description="ElevenLabs TTS model.",
        json_schema_extra={
            "examples": ELEVENLABS_TTS_MODELS,
            "allow_custom_input": True,
        },
    )
    base_url: str = Field(
        default="https://api.elevenlabs.io",
        description=(
            "ElevenLabs API base URL. Override to use a Data Residency endpoint "
            "(e.g. https://api.eu.residency.elevenlabs.io) for GDPR / HIPAA / "
            "regional compliance."
        ),
    )


@register_tts
class GoogleTTSConfiguration(BaseTTSConfiguration):
    model_config = GOOGLE_CLOUD_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.GOOGLE] = ServiceProviders.GOOGLE
    model: str = Field(
        default="chirp_3_hd",
        description=(
            "Google Cloud low-latency TTS engine. Dograh maps this to Pipecat's "
            "streaming Google TTS service for Chirp 3 HD and Journey voices."
        ),
        json_schema_extra={
            "examples": GOOGLE_TTS_MODELS,
            "allow_custom_input": True,
        },
    )
    voice: str = Field(
        default="en-US-Chirp3-HD-Charon",
        description="Google Cloud voice name. Use a Chirp 3 HD or Journey voice for streaming TTS.",
        json_schema_extra={
            "examples": GOOGLE_TTS_VOICES,
            "allow_custom_input": True,
        },
    )
    language: str = Field(
        default="en-US",
        description="BCP-47 language code for synthesis.",
        json_schema_extra={
            "examples": GOOGLE_TTS_LANGUAGES,
            "allow_custom_input": True,
        },
    )
    speed: float = Field(
        default=1.0,
        ge=0.25,
        le=2.0,
        description="Speech speed multiplier for Google streaming TTS.",
    )
    location: str | None = Field(
        default=None,
        description=(
            "Optional Google Cloud regional Text-to-Speech endpoint (for example "
            "'us-central1'). Leave blank to use the default endpoint."
        ),
    )
    credentials: str | None = Field(
        default=None,
        description=(
            "Paste the entire Google Cloud service-account JSON. If omitted, "
            "the server falls back to Application Default Credentials (ADC)."
        ),
        json_schema_extra={"multiline": True},
    )
    api_key: str | list[str] | None = Field(
        default=None,
        description="Not used for Google Cloud TTS. Leave blank.",
    )


@register_tts
class OpenAITTSService(BaseTTSConfiguration):
    model_config = OPENAI_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.OPENAI] = ServiceProviders.OPENAI
    model: str = Field(
        default=OPENAI_TTS_DEFAULT_MODEL,
        description="OpenAI TTS model.",
        json_schema_extra={
            "examples": list(OPENAI_TTS_MODELS),
            "allow_custom_input": True,
        },
    )
    voice_type: Literal["builtin", "custom"] = Field(
        default=VOICE_TYPE_BUILTIN,
        description="Built-in OpenAI voice, or a Custom OpenAI Voice ID.",
        json_schema_extra={"examples": [VOICE_TYPE_BUILTIN, VOICE_TYPE_CUSTOM]},
    )
    voice: str = Field(
        default=OPENAI_TTS_DEFAULT_VOICE,
        description="OpenAI TTS voice. Marin and Cedar are recommended.",
        json_schema_extra={
            "examples": list(OPENAI_TTS_VOICES),
            "voice_catalog": OPENAI_TTS_VOICE_CATALOG,
            "show_when": {"voice_type": VOICE_TYPE_BUILTIN},
        },
    )
    custom_voice_id: str | None = Field(
        default=None,
        title="Voice ID",
        description=(
            "Custom OpenAI Voice ID (e.g. voice_123abc). Requires a project "
            "with Custom Voice access."
        ),
        json_schema_extra={"show_when": {"voice_type": VOICE_TYPE_CUSTOM}},
    )
    voice_instructions: str | None = Field(
        default=None,
        title="Voice Delivery Instructions",
        description=VOICE_INSTRUCTIONS_DESCRIPTION,
        json_schema_extra={"multiline": True},
    )
    base_url: str = Field(
        default="https://api.openai.com/v1",
        description="Override only if using an OpenAI-compatible API (e.g. local TTS, proxy).",
    )

    def validate_voice_selection(self):
        # A base_url override targets OpenAI-compatible servers (Kokoro, etc.)
        # that have their own voice names, so only validate against the
        # official catalog for the real OpenAI endpoint.
        if self.base_url.rstrip("/") != "https://api.openai.com/v1" and (
            self.voice_type == VOICE_TYPE_BUILTIN
        ):
            return self
        return _openai_voice_fields_check(self, voices=OPENAI_TTS_VOICES, surface="TTS")

    @model_validator(mode="after")
    def _validate_voice(self):
        return self.validate_voice_selection()


DOGRAH_TTS_MODELS = ["default"]


@register_tts
class DograhTTSService(BaseTTSConfiguration):
    model_config = DOGRAH_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.DOGRAH] = ServiceProviders.DOGRAH
    model: str = Field(
        default="default",
        description="Dograh TTS tier.",
        json_schema_extra={"examples": DOGRAH_TTS_MODELS},
    )
    voice: str = Field(
        default="default",
        description="Voice preset.",
        json_schema_extra={"allow_custom_input": True},
    )
    speed: float = Field(default=1.0, ge=0.5, le=2.0, description="Speed of the voice.")


CARTESIA_TTS_MODELS = ["sonic-3.5", "sonic-3"]
INWORLD_TTS_MODELS = ["inworld-tts-2"]
INWORLD_TTS_VOICES = ["Ashley"]
INWORLD_TTS_LANGUAGES = ["en-US"]


@register_tts
class CartesiaTTSConfiguration(BaseTTSConfiguration):
    model_config = CARTESIA_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.CARTESIA] = ServiceProviders.CARTESIA
    model: str = Field(
        default="sonic-3.5",
        description="Cartesia TTS model.",
        json_schema_extra={"examples": CARTESIA_TTS_MODELS},
    )
    voice: str = Field(
        default="3faa81ae-d3d8-4ab1-9e44-e50e46d33c30",
        description="Cartesia voice UUID from your Cartesia dashboard.",
    )
    speed: float = Field(default=1.0, ge=0.6, le=1.5, description="Speed of the voice.")
    volume: float = Field(
        default=1.0,
        ge=0.5,
        le=2.0,
        description="Volume multiplier for generated speech.",
    )
    language: str = Field(
        default="en",
        description="Cartesia language code for TTS synthesis (e.g. 'en', 'tr', 'fr', 'de').",
        json_schema_extra={"allow_custom_input": True},
    )


@register_tts
class InworldTTSConfiguration(BaseTTSConfiguration):
    model_config = INWORLD_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.INWORLD] = ServiceProviders.INWORLD
    model: str = Field(
        default="inworld-tts-2",
        description="Inworld TTS model.",
        json_schema_extra={"examples": INWORLD_TTS_MODELS, "allow_custom_input": True},
    )
    voice: str = Field(
        default="Ashley",
        description=(
            "Inworld voice ID. Use Ashley for the default warm English voice, "
            "or a workspace voice ID for a cloned/custom voice."
        ),
        json_schema_extra={"examples": INWORLD_TTS_VOICES, "allow_custom_input": True},
    )
    language: str = Field(
        default="en-US",
        description="BCP-47 language code for synthesis.",
        json_schema_extra={
            "examples": INWORLD_TTS_LANGUAGES,
            "allow_custom_input": True,
        },
    )
    speed: float = Field(
        default=1.0,
        ge=0.25,
        le=4.0,
        description="Speech speed multiplier.",
    )
    delivery_mode: Literal["STABLE", "BALANCED", "CREATIVE"] = Field(
        default="BALANCED",
        description=(
            "Controls stability versus expressiveness for inworld-tts-2 "
            "(STABLE, BALANCED, or CREATIVE)."
        ),
    )


@register_tts
class SarvamTTSConfiguration(BaseTTSConfiguration):
    model_config = SARVAM_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.SARVAM] = ServiceProviders.SARVAM
    model: str = Field(
        default="bulbul:v2",
        description="Sarvam TTS model (voice list depends on this).",
        json_schema_extra={"examples": SARVAM_TTS_MODELS},
    )
    voice: str = Field(
        default="anushka",
        description="Sarvam voice name or custom voice ID.",
        json_schema_extra={
            "examples": SARVAM_V2_VOICES,
            "allow_custom_input": True,
            "model_options": {
                "bulbul:v2": SARVAM_V2_VOICES,
                "bulbul:v3": SARVAM_V3_VOICES,
            },
        },
    )
    language: str = Field(
        default="hi-IN",
        description="BCP-47 Indian-language code (e.g. hi-IN, en-IN).",
        json_schema_extra={"examples": SARVAM_LANGUAGES},
    )
    speed: float = Field(
        default=1.0,
        ge=0.5,
        le=2.0,
        description="Speech speed multiplier.",
    )


CAMB_TTS_MODELS = ["mars-flash", "mars-pro", "mars-instruct"]


@register_tts
class CambTTSConfiguration(BaseTTSConfiguration):
    model_config = CAMB_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.CAMB] = ServiceProviders.CAMB
    model: str = Field(
        default="mars-flash",
        description="Camb.ai TTS model.",
        json_schema_extra={"examples": CAMB_TTS_MODELS},
    )
    voice: str = Field(default="147320", description="Camb.ai voice ID.")
    language: str = Field(default="en-us", description="BCP-47 language code.")


RIME_TTS_MODELS = ["arcana", "mistv3", "mistv2", "mist"]
RIME_TTS_LANGUAGES = ["en", "de", "fr", "es", "hi"]


@register_tts
class RimeTTSConfiguration(BaseTTSConfiguration):
    model_config = RIME_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.RIME] = ServiceProviders.RIME
    model: str = Field(
        default="arcana",
        description="Rime TTS model.",
        json_schema_extra={"examples": RIME_TTS_MODELS, "allow_custom_input": True},
    )
    voice: str = Field(
        default="celeste",
        description="Rime voice ID.",
    )
    speed: float = Field(
        default=1.0, ge=0.5, le=2.0, description="Speech speed multiplier."
    )
    language: str = Field(
        default="en",
        description="ISO 639-1 language code.",
        json_schema_extra={"examples": RIME_TTS_LANGUAGES, "allow_custom_input": True},
    )


SPEACHES_TTS_MODELS = ["hexgrad/Kokoro-82M"]


@register_tts
class SpeachesTTSConfiguration(BaseTTSConfiguration):
    model_config = SPEACHES_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.SPEACHES] = ServiceProviders.SPEACHES
    model: str = Field(
        default="kokoro",
        description="Model name as served by your TTS endpoint (e.g. Kokoro-FastAPI).",
        json_schema_extra={
            "examples": SPEACHES_TTS_MODELS,
            "allow_custom_input": True,
        },
    )
    voice: str = Field(
        default="af_heart",
        json_schema_extra={"allow_custom_input": True},
        description="Voice ID for the TTS engine.",
    )
    base_url: str = Field(
        default="http://localhost:8000/v1",
        description="OpenAI-compatible TTS endpoint (Kokoro-FastAPI, etc.).",
    )
    speed: float = Field(
        default=1.0, ge=0.25, le=4.0, description="Speech speed (0.25 to 4.0)."
    )
    api_key: str | list[str] | None = Field(
        default=None,
        description="Usually not required for self-hosted TTS. Leave blank unless enforced.",
    )


MINIMAX_TTS_MODELS = ["speech-2.8-hd", "speech-2.8-turbo"]
MINIMAX_TTS_VOICES = [
    "English_Graceful_Lady",
    "English_Insightful_Speaker",
    "English_radiant_girl",
    "English_Persuasive_Man",
    "English_Lucky_Robot",
    "English_expressive_narrator",
]


@register_tts
class MiniMaxTTSConfiguration(BaseTTSConfiguration):
    provider: Literal[ServiceProviders.MINIMAX] = ServiceProviders.MINIMAX
    model: str = Field(
        default="speech-2.8-hd",
        description="MiniMax TTS model.",
        json_schema_extra={"examples": MINIMAX_TTS_MODELS},
    )
    voice: str = Field(
        default="English_Graceful_Lady",
        description="MiniMax voice ID.",
        json_schema_extra={"examples": MINIMAX_TTS_VOICES, "allow_custom_input": True},
    )
    base_url: str = Field(
        default="https://api.minimax.io/v1/t2a_v2",
        description=(
            "MiniMax TTS API endpoint (must include the /v1/t2a_v2 path). "
            "Defaults to the global endpoint; override with "
            "https://api.minimaxi.chat/v1/t2a_v2 (mainland China) or "
            "https://api-uw.minimax.io/v1/t2a_v2 (US-West)."
        ),
    )
    speed: float = Field(
        default=1.0, ge=0.5, le=2.0, description="Speech speed (0.5 to 2.0)."
    )
    group_id: str = Field(
        description="MiniMax Group ID (found in your MiniMax dashboard under Account → Group).",
    )


@register_tts
class AzureSpeechTTSConfiguration(BaseTTSConfiguration):
    model_config = AZURE_SPEECH_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.AZURE_SPEECH] = ServiceProviders.AZURE_SPEECH
    model: str = Field(
        default="neural",
        description="Azure Speech synthesis engine (neural voices only).",
        json_schema_extra={"examples": ["neural"]},
    )
    region: str = Field(
        default="eastus",
        description="Azure region for Speech Services (e.g. 'eastus', 'westeurope').",
        json_schema_extra={
            "examples": AZURE_SPEECH_REGIONS,
        },
    )
    voice: str = Field(
        default="en-US-AriaNeural",
        description="Azure Neural voice name (e.g. 'en-US-AriaNeural').",
        json_schema_extra={
            "examples": AZURE_SPEECH_TTS_VOICES,
            "allow_custom_input": True,
        },
    )
    language: str = Field(
        default="en-US",
        description="BCP-47 language code for synthesis.",
        json_schema_extra={
            "examples": AZURE_SPEECH_TTS_LANGUAGES,
            "allow_custom_input": True,
        },
    )
    speed: float = Field(
        default=1.0,
        ge=0.5,
        le=2.0,
        description="Speech speed multiplier (0.5 to 2.0).",
    )


SMALLEST_PROVIDER_MODEL_CONFIG = provider_model_config(
    "Smallest AI",
    description="Smallest AI ultralow-latency TTS (Waves) and STT (Pulse) APIs.",
    provider_docs_url="https://smallest.ai/docs",
)


@register_tts
class SmallestAITTSConfiguration(BaseTTSConfiguration):
    model_config = SMALLEST_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.SMALLEST] = ServiceProviders.SMALLEST
    model: str = Field(
        default="lightning_v3.1",
        description="Smallest AI TTS model. lightning_v3.1_pro is the premium pool (American, British, Indian accents); lightning_v3.1 is the standard pool with 217 voices across 12 languages.",
        json_schema_extra={"examples": SMALLEST_TTS_MODELS},
    )
    voice: str = Field(
        default="sophia",
        description="Smallest AI voice ID. Available voices differ by model: lightning_v3.1 has a broad multilingual pool; lightning_v3.1_pro has premium American, British, and Indian accent voices (English + Hindi only).",
        json_schema_extra={
            "examples": list(SMALLEST_TTS_VOICES),
            "allow_custom_input": True,
            "model_options": {
                "lightning_v3.1": list(SMALLEST_TTS_VOICES),
                "lightning_v3.1_pro": list(SMALLEST_TTS_PRO_VOICES),
            },
        },
    )
    language: str = Field(
        default="en",
        description="ISO 639-1 language code for synthesis.",
        json_schema_extra={
            "examples": SMALLEST_TTS_LANGUAGES,
            "allow_custom_input": True,
        },
    )
    speed: float = Field(
        default=1.0,
        ge=0.5,
        le=2.0,
        description="Speech speed multiplier (0.5 to 2.0).",
    )


XAI_TTS_VOICES = ["eve", "ara", "leo", "rex", "sal"]


@register_tts
class XAITTSConfiguration(BaseServiceConfiguration):
    model_config = XAI_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.XAI] = ServiceProviders.XAI
    voice: str = Field(
        default="eve",
        description="xAI voice persona.",
        json_schema_extra={"examples": XAI_TTS_VOICES, "allow_custom_input": True},
    )
    language: str = Field(
        default="en",
        description="BCP-47 language code for synthesis (e.g. 'en', 'fr', 'de'), or 'auto' for automatic language detection.",
        json_schema_extra={"allow_custom_input": True},
    )

    @computed_field
    @property
    def model(self) -> str:
        # xAI TTS has no separate model selector; the voice fully specifies the
        # output. A constant keeps the shared `.model` contract satisfied.
        return "xai-tts"


LMNT_TTS_MODELS = ["aurora", "blizzard"]
LMNT_TTS_VOICES = ["lily", "daniel", "ava", "caleb", "leah", "zeke"]


@register_tts
class LmntTTSConfiguration(BaseTTSConfiguration):
    model_config = LMNT_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.LMNT] = ServiceProviders.LMNT
    model: str = Field(
        default="aurora",
        description=(
            "LMNT TTS model. 'aurora' is the general-purpose model; 'blizzard' "
            "targets more expressive, conversational speech."
        ),
        json_schema_extra={"examples": LMNT_TTS_MODELS},
    )
    voice: str = Field(
        default="lily",
        description=(
            "LMNT voice ID. Use a stock voice name or a custom voice ID from "
            "your LMNT account."
        ),
        json_schema_extra={"examples": LMNT_TTS_VOICES, "allow_custom_input": True},
    )
    language: str = Field(
        default="en",
        description=(
            "Language code for synthesis (e.g. 'en', 'es', 'fr', 'de', 'pt', "
            "'zh', 'ko', 'hi')."
        ),
        json_schema_extra={"allow_custom_input": True},
    )


# --- HOPWHISTLE_FISH_TTS_V1 : fish.audio TTS ------------------------------------
# `voice` is Fish's reference_id: the 32-char hex id of a voice model. Clone one
# in the Hopwhistle Voice Studio (/voice-studio) and paste the id here, or take
# it from a model URL on fish.audio.
#
# Emotion cues ([happy], [whispering], [break]) and fine-grained control
# (<|phoneme_start|>...<|phoneme_end|>) are INLINE TEXT, not parameters — they
# travel in whatever the LLM emits. Verified that Dograh's XMLFunctionTagFilter
# only strips `<function=...>` markup, so both marker syntaxes reach Fish
# untouched. Teach the agent to emit them via its globalNode prompt.
FISH_TTS_MODELS = ("s2.1-pro-free", "s2.1-pro", "s2-pro", "s1")
FISH_TTS_LATENCY_MODES = ("balanced", "normal")

FISH_PROVIDER_MODEL_CONFIG = provider_model_config(
    "Fish Audio",
    description="Fish Audio streaming TTS with instant and pro voice cloning.",
    provider_docs_url="https://docs.fish.audio",
)


@register_tts
class FishAudioTTSConfiguration(BaseTTSConfiguration):
    model_config = FISH_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.FISH] = ServiceProviders.FISH
    model: str = Field(
        default="s2.1-pro-free",
        description=(
            "Fish Audio TTS model. s2.1-pro-free is the same model as s2.1-pro at "
            "$0, but WITHOUT a time-to-first-audio guarantee — fine for the Voice "
            "Studio and pilot dialing, a real risk of dead air on production "
            "outbound. Switch to s2.1-pro when you go to volume."
        ),
        json_schema_extra={
            "examples": list(FISH_TTS_MODELS),
            "allow_custom_input": True,
        },
    )
    voice: str = Field(
        default=DEFAULT_FISH_VOICE,
        description=(
            "Pick 'Auto — Local Accent by Area Code' to answer each prospect in "
            "the cloned regional voice for their area code, or a fixed regional "
            "voice. You can still enter any Fish reference_id manually. Empty "
            "uses the standard voice."
        ),
        # The form renders VoiceSelector (browsable list + manual entry) only
        # when custom input is off.
        json_schema_extra={"allow_custom_input": False},
    )
    latency: str = Field(
        default="balanced",
        description=(
            "Fish streaming latency mode. 'balanced' (Fish's default) is the LOWER "
            "latency option at ~300ms time-to-first-audio — keep it for dialing. "
            "'normal' is more stable but slower, for narration. Note this reads "
            "backwards from the names; it matches Fish's docs, not pipecat's "
            "docstring, which has them inverted."
        ),
        json_schema_extra={
            "examples": list(FISH_TTS_LATENCY_MODES),
            "allow_custom_input": True,
        },
    )
    speed: float = Field(
        default=1.0,
        ge=0.5,
        le=2.0,
        description="Speech speed multiplier (0.5 to 2.0).",
    )
    volume: int = Field(
        default=0,
        ge=-20,
        le=20,
        description="Volume adjustment in dB (-20 to 20).",
    )
    normalize: bool = Field(
        default=True,
        description=(
            "Let Fish normalize numbers, dates and currency before synthesis. "
            "Leave this ON: phoneme tags survive normalization, and turning it "
            "off makes Fish read prices, dates and phone numbers unreliably — "
            "which is most of what an insurance agent says."
        ),
    )

    @field_validator("voice")
    @classmethod
    def replace_removed_voice(cls, v):
        # Configs saved with a removed local-accent voice load (and re-save)
        # as the standard voice instead.
        return DEFAULT_FISH_VOICE if is_blocked_fish_voice(v) else v


# --- end HOPWHISTLE_FISH_TTS_V1 ------------------------------------------------


HOPVOICE_TTS_MODELS = ("native-fast", "native-premium")


@register_tts
class HopvoiceTTSConfiguration(BaseTTSConfiguration):
    model_config = HOPVOICE_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.HOPVOICE] = ServiceProviders.HOPVOICE
    model: str = Field(
        default="native-fast",
        description=(
            "Hopvoice model profile. native-fast targets the 0.6B streaming Base "
            "worker; native-premium targets the 1.7B Base worker."
        ),
        json_schema_extra={
            "examples": list(HOPVOICE_TTS_MODELS),
            "allow_custom_input": True,
        },
    )
    voice: str = Field(
        default="alex_fec_v1",
        description=(
            "Hopvoice voice_id from the sidecar voice registry "
            "(services/hopvoice/voices/voices.json). alex_fec_v1 is Alex, the "
            "Final Expense Center agent voice. The ID must resolve to a voice "
            "asset with synthetic-use rights."
        ),
        json_schema_extra={"allow_custom_input": True},
    )
    language: str = Field(
        default="en",
        description="Language hint carried with the persistent TTS session.",
        json_schema_extra={"allow_custom_input": True},
    )
    endpoint: str = Field(
        default="http://hopvoice:8787",
        description=(
            "Hopvoice service base URL. The native adapter normalizes this to "
            "the persistent /v1/tts/ws WebSocket endpoint."
        ),
    )
    voice_instructions: str | None = Field(
        default=None,
        title="Voice Delivery Instructions",
        description=(
            "Delivery-only guidance sent to Hopvoice for prosody and style. It "
            "must never change the factual text supplied by the agent."
        ),
        json_schema_extra={"multiline": True},
    )
    api_key: str | list[str] | None = Field(
        default=None,
        description=(
            "Optional Hopvoice bearer token. Recommended outside an isolated "
            "private network."
        ),
    )


TTSConfig = Annotated[
    Union[
        DeepgramTTSConfiguration,
        GoogleTTSConfiguration,
        OpenAITTSService,
        ElevenlabsTTSConfiguration,
        CartesiaTTSConfiguration,
        InworldTTSConfiguration,
        DograhTTSService,
        SarvamTTSConfiguration,
        CambTTSConfiguration,
        RimeTTSConfiguration,
        SpeachesTTSConfiguration,
        MiniMaxTTSConfiguration,
        AzureSpeechTTSConfiguration,
        SmallestAITTSConfiguration,
        XAITTSConfiguration,
        LmntTTSConfiguration,
        FishAudioTTSConfiguration,  # HOPWHISTLE_FISH_TTS_V1
        HopvoiceTTSConfiguration,
    ],
    Field(discriminator="provider"),
]

###################################################### STT ########################################################################


@register_stt
class DeepgramSTTConfiguration(BaseSTTConfiguration):
    model_config = DEEPGRAM_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.DEEPGRAM] = ServiceProviders.DEEPGRAM
    model: str = Field(
        default="nova-3-general",
        description="Deepgram STT model.",
        json_schema_extra={"examples": DEEPGRAM_STT_MODELS},
    )
    language: str = Field(
        default="multi",
        description=(
            "Language code. 'multi' enables Nova-3 auto-detect and omits "
            "language hints for Flux multilingual auto-detect."
        ),
        json_schema_extra={
            "examples": DEEPGRAM_LANGUAGES,
            "model_options": {
                "nova-3-general": DEEPGRAM_LANGUAGES,
                "flux-general-en": ("en",),
                "flux-general-multi": DEEPGRAM_FLUX_MULTILINGUAL_LANGUAGE_OPTIONS,
            },
        },
    )


@register_stt
class CartesiaSTTConfiguration(BaseSTTConfiguration):
    model_config = CARTESIA_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.CARTESIA] = ServiceProviders.CARTESIA
    model: str = Field(
        default="ink-whisper",
        description="Cartesia STT model.",
        json_schema_extra={"examples": CARTESIA_STT_MODELS},
    )
    language: str = Field(
        default="en",
        description="ISO 639-1 language code. ink-2 currently supports English only.",
        json_schema_extra={
            "examples": CARTESIA_STT_LANGUAGES,
            "model_options": {
                "ink-2": CARTESIA_INK_2_STT_LANGUAGES,
                "ink-whisper": CARTESIA_INK_WHISPER_STT_LANGUAGES,
            },
        },
    )


OPENAI_STT_MODELS = ["gpt-4o-transcribe"]


@register_stt
class OpenAISTTConfiguration(BaseSTTConfiguration):
    model_config = OPENAI_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.OPENAI] = ServiceProviders.OPENAI
    model: str = Field(
        default="gpt-4o-transcribe",
        description="OpenAI transcription model.",
        json_schema_extra={"examples": OPENAI_STT_MODELS},
    )
    base_url: str = Field(
        default="https://api.openai.com/v1",
        description="Override only if using an OpenAI-compatible API (e.g. local STT, proxy).",
    )


@register_stt
class GoogleSTTConfiguration(BaseSTTConfiguration):
    model_config = GOOGLE_CLOUD_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.GOOGLE] = ServiceProviders.GOOGLE
    model: str = Field(
        default="latest_long",
        description="Google Cloud Speech-to-Text V2 recognition model.",
        json_schema_extra={
            "examples": GOOGLE_STT_MODELS,
            "allow_custom_input": True,
        },
    )
    language: str = Field(
        default="en-US",
        description="Primary BCP-47 language code for recognition.",
        json_schema_extra={
            "examples": GOOGLE_STT_LANGUAGES,
            "allow_custom_input": True,
            "docs_url": "https://docs.cloud.google.com/speech-to-text/docs/speech-to-text-supported-languages",
        },
    )
    location: str = Field(
        default="global",
        description="Google Cloud Speech-to-Text region (for example 'global' or 'us-central1').",
    )
    credentials: str | None = Field(
        default=None,
        description=(
            "Paste the entire Google Cloud service-account JSON. If omitted, "
            "the server falls back to Application Default Credentials (ADC)."
        ),
        json_schema_extra={"multiline": True},
    )
    api_key: str | list[str] | None = Field(
        default=None,
        description="Not used for Google Cloud STT. Leave blank.",
    )


# Dograh STT Service
DOGRAH_STT_MODELS = ["default"]
DOGRAH_STT_LANGUAGES = DEEPGRAM_LANGUAGES
# Languages auto-detected when the Dograh STT language is "multi". Dograh STT runs
# Deepgram Flux multilingual under the hood, which only auto-detects this subset —
# not the full DOGRAH_STT_LANGUAGES list offered for explicit single-language selection.
DOGRAH_MULTILINGUAL_AUTODETECT_LANGUAGES = DEEPGRAM_FLUX_MULTILINGUAL_LANGUAGES


@register_stt
class DograhSTTService(BaseSTTConfiguration):
    model_config = DOGRAH_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.DOGRAH] = ServiceProviders.DOGRAH
    model: str = Field(
        default="default",
        description="Dograh STT tier.",
        json_schema_extra={"examples": DOGRAH_STT_MODELS},
    )
    language: str = Field(
        default="multi",
        description="Language code; use 'multi' for auto-detect.",
        json_schema_extra={"examples": DOGRAH_STT_LANGUAGES},
    )


@register_stt
class SarvamSTTConfiguration(BaseSTTConfiguration):
    model_config = SARVAM_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.SARVAM] = ServiceProviders.SARVAM
    model: str = Field(
        default="saarika:v2.5",
        description=(
            "Sarvam STT model. saarika:v2.5 transcribes in the spoken language; "
            "saaras:v3 is the recommended model with flexible output modes."
        ),
        json_schema_extra={"examples": SARVAM_STT_MODELS},
    )
    language: str = Field(
        default="unknown",
        description=(
            "BCP-47 language code. Use unknown for automatic language detection."
        ),
        json_schema_extra={
            "examples": SARVAM_STT_LANGUAGES_V25,
            "model_options": {
                "saarika:v2.5": SARVAM_STT_LANGUAGES_V25,
                "saaras:v3": SARVAM_STT_LANGUAGES_V3,
            },
        },
    )


@register_stt
class SpeechmaticsSTTConfiguration(BaseSTTConfiguration):
    model_config = SPEECHMATICS_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.SPEECHMATICS] = ServiceProviders.SPEECHMATICS
    model: str = Field(
        default="enhanced",
        description="Speechmatics operating point: 'standard' or 'enhanced'.",
    )
    language: str = Field(
        default="en",
        description="ISO 639-1 language code.",
        json_schema_extra={"examples": SPEECHMATICS_STT_LANGUAGES},
    )


SPEACHES_STT_MODELS = [
    "Systran/faster-distil-whisper-small.en",
    "Systran/faster-whisper-large-v3",
]
SPEACHES_STT_LANGUAGES = ["en", "ar", "nl", "fr", "de", "hi", "it", "pt", "es"]


@register_stt
class SpeachesSTTConfiguration(BaseSTTConfiguration):
    model_config = SPEACHES_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.SPEACHES] = ServiceProviders.SPEACHES
    model: str = Field(
        default="Systran/faster-distil-whisper-small.en",
        description="Whisper model identifier as served by your STT endpoint.",
        json_schema_extra={
            "examples": SPEACHES_STT_MODELS,
            "allow_custom_input": True,
        },
    )
    language: str = Field(
        default="en",
        description="ISO 639-1 language code.",
        json_schema_extra={
            "examples": SPEACHES_STT_LANGUAGES,
            "allow_custom_input": True,
        },
    )
    base_url: str = Field(
        default="http://localhost:8000/v1",
        description="OpenAI-compatible STT endpoint (Speaches, etc.).",
    )
    api_key: str | list[str] | None = Field(
        default=None,
        description="Usually not required for self-hosted STT. Leave blank unless enforced.",
    )


HUGGINGFACE_STT_MODELS = [
    "openai/whisper-large-v3-turbo",
    "openai/whisper-large-v3",
]


@register_stt
class HuggingFaceSTTConfiguration(BaseSTTConfiguration):
    model_config = HUGGINGFACE_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.HUGGINGFACE] = ServiceProviders.HUGGINGFACE
    model: str = Field(
        default="openai/whisper-large-v3-turbo",
        description="Hugging Face ASR model identifier served through Inference Providers.",
        json_schema_extra={
            "examples": HUGGINGFACE_STT_MODELS,
            "allow_custom_input": True,
        },
    )
    base_url: str = Field(
        default="https://router.huggingface.co/hf-inference",
        description="Hugging Face Inference Providers router base URL.",
    )
    bill_to: str | None = Field(
        default=None,
        description="Optional Hugging Face organization or user to bill using X-HF-Bill-To.",
    )
    return_timestamps: bool = Field(
        default=False,
        description="Request timestamp chunks when supported by the selected provider/model.",
    )


@register_stt
class AssemblyAISTTConfiguration(BaseSTTConfiguration):
    """AssemblyAI Streaming v3 (wss://streaming.assemblyai.com/v3/ws).

    The platform default STT for cascaded voice pipelines. Fields marked
    ``advanced`` are collapsed in the configuration form.
    """

    model_config = ASSEMBLYAI_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.ASSEMBLYAI] = ServiceProviders.ASSEMBLYAI
    model: str = Field(
        default=ASSEMBLYAI_DEFAULT_MODEL,
        description=(
            "AssemblyAI streaming model. assemblyai-stt-3-7-realtime-agent is "
            "built for voice agents."
        ),
        json_schema_extra={"examples": ASSEMBLYAI_STT_MODELS},
    )
    language: str = Field(
        default="en",
        description=(
            "Caller language. 'multi' declares English and Spanish; the model "
            "code-switches between them."
        ),
        json_schema_extra={"examples": ASSEMBLYAI_STT_LANGUAGES},
    )
    api_key: str | list[str] | None = Field(
        default=None,
        description=(
            "Optional AssemblyAI API key. Leave blank to use the platform key "
            "configured on the server."
        ),
    )
    mode: Literal["balanced", "min_latency", "max_accuracy"] = Field(
        default=ASSEMBLYAI_DEFAULT_MODE,
        description=(
            "Latency/accuracy preset for end-of-turn: min_latency, balanced or "
            "max_accuracy."
        ),
        json_schema_extra={"examples": ASSEMBLYAI_MODES, "advanced": True},
    )
    turn_detection: Literal["assemblyai", "pipecat"] = Field(
        default="assemblyai",
        description=(
            "Who decides when the caller has finished: 'assemblyai' (semantic "
            "end of turn, the STT owns turn boundaries) or 'pipecat' (local VAD "
            "and turn settings; AssemblyAI only transcribes)."
        ),
        json_schema_extra={
            "examples": ASSEMBLYAI_TURN_DETECTION_OPTIONS,
            "advanced": True,
        },
    )
    voice_focus: Literal["near-field", "far-field", "off"] = Field(
        default="near-field",
        description=(
            "Isolate the primary voice and suppress background noise. "
            "near-field suits phones and headsets. Adds to the per-hour price."
        ),
        json_schema_extra={
            "examples": ASSEMBLYAI_VOICE_FOCUS_OPTIONS,
            "advanced": True,
        },
    )
    agent_context: bool = Field(
        default=True,
        description=(
            "Send the agent's last question to AssemblyAI so short replies "
            "(yes/no, ages, states, names) are transcribed accurately."
        ),
        json_schema_extra={"advanced": True},
    )
    keyterms: bool = Field(
        default=True,
        description="Boost the workflow's dictionary words (keyterm prompting).",
        json_schema_extra={"advanced": True},
    )
    encoding: Literal["auto", "pcm_mulaw", "pcm_s16le"] = Field(
        default="auto",
        description=(
            "Audio encoding sent to AssemblyAI. auto sends phone calls (8 kHz) "
            "as native G.711 mu-law and other audio as 16-bit PCM."
        ),
        json_schema_extra={"examples": ASSEMBLYAI_ENCODINGS, "advanced": True},
    )

    @field_validator("model", mode="before")
    @classmethod
    def upgrade_retired_model(cls, value):
        # Saved configs that still name u3-rt-pro (or another retired model)
        # load as the current voice-agent model.
        return upgrade_assemblyai_model(value)


@register_stt
class GladiaSTTConfiguration(BaseSTTConfiguration):
    model_config = GLADIA_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.GLADIA] = ServiceProviders.GLADIA
    model: str = Field(
        default="solaria-1",
        description="Gladia STT model.",
        json_schema_extra={"examples": GLADIA_STT_MODELS},
    )
    language: str = Field(
        default="en",
        description="ISO 639-1 language code.",
        json_schema_extra={"examples": GLADIA_STT_LANGUAGES},
    )


@register_stt
class AzureSpeechSTTConfiguration(BaseSTTConfiguration):
    model_config = AZURE_SPEECH_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.AZURE_SPEECH] = ServiceProviders.AZURE_SPEECH
    model: str = Field(
        default="latest_long",
        description="Azure Speech recognition model (use 'latest_long' for continuous recognition).",
        json_schema_extra={"examples": ["latest_long", "latest_short"]},
    )
    region: str = Field(
        default="eastus",
        description="Azure region for Speech Services (e.g. 'eastus', 'westeurope').",
        json_schema_extra={
            "examples": AZURE_SPEECH_REGIONS,
        },
    )
    language: str = Field(
        default="en-US",
        description="BCP-47 language code for recognition.",
        json_schema_extra={
            "examples": AZURE_SPEECH_STT_LANGUAGES,
            "allow_custom_input": True,
        },
    )


SMALLEST_STT_MODELS = ["pulse"]
SMALLEST_STT_LANGUAGES = [
    "en",
    "hi",
    "fr",
    "de",
    "es",
    "it",
    "nl",
    "pl",
    "ru",
    "pt",
    "bn",
    "gu",
    "kn",
    "ml",
    "mr",
    "ta",
    "te",
    "pa",
    "or",
    "bg",
    "cs",
    "da",
    "et",
    "fi",
    "hu",
    "lt",
    "lv",
    "mt",
    "ro",
    "sk",
    "sv",
    "uk",
]


@register_stt
class ElevenlabsSTTConfiguration(BaseSTTConfiguration):
    model_config = ELEVENLABS_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.ELEVENLABS] = ServiceProviders.ELEVENLABS
    model: str = Field(
        default="scribe_v2_realtime",
        description="ElevenLabs realtime STT model.",
        json_schema_extra={
            "examples": ELEVENLABS_STT_MODELS,
            "allow_custom_input": True,
        },
    )
    language: str = Field(
        default="en",
        description=(
            "ISO 639-1 language code for transcription. "
            "Use 'auto' to let ElevenLabs detect the language."
        ),
        json_schema_extra={
            "examples": ELEVENLABS_STT_LANGUAGES,
            "allow_custom_input": True,
        },
    )
    base_url: str = Field(
        default="https://api.elevenlabs.io",
        description=(
            "ElevenLabs API base URL. Override to use a Data Residency endpoint "
            "(e.g. https://api.eu.residency.elevenlabs.io) for GDPR / HIPAA / "
            "regional compliance."
        ),
    )


@register_stt
class SmallestAISTTConfiguration(BaseSTTConfiguration):
    model_config = SMALLEST_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.SMALLEST] = ServiceProviders.SMALLEST
    model: str = Field(
        default="pulse",
        description="Smallest AI STT model. Supports 38 languages with real-time streaming.",
        json_schema_extra={"examples": SMALLEST_STT_MODELS},
    )
    language: str = Field(
        default="en",
        description="ISO 639-1 language code for transcription.",
        json_schema_extra={
            "examples": SMALLEST_STT_LANGUAGES,
            "allow_custom_input": True,
        },
    )


HOPSTT_DEFAULT_ENDPOINT = "http://hopstt-live:8790"
HOPSTT_STT_MODELS = (
    "nemotron-3.5-streaming",
    "nemotron-en-streaming",
    "voxtral-realtime",
)
# "auto" (language detection) only works on multilingual models; the server
# rejects it with invalid_config for English-only ones.
HOPSTT_STT_LANGUAGES = ("en", "es", "auto")
HOPSTT_CHUNK_MS_OPTIONS = (80, 160, 320, 560, 1120)
HOPSTT_DEFAULT_TTFS_P99 = 0.5


@register_stt
class HopSTTSTTConfiguration(BaseSTTConfiguration):
    """Self-hosted HopSTT live streaming (services/hopstt/PROTOCOL.md §2).

    Fields marked ``advanced`` are collapsed in the configuration form; their
    defaults are right for production telephony.
    """

    model_config = HOPSTT_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.HOPSTT] = ServiceProviders.HOPSTT
    model: str = Field(
        default="nemotron-3.5-streaming",
        description=(
            "HopSTT streaming model id (from the server's /v1/models). "
            "nemotron-3.5-streaming covers English and Spanish."
        ),
        json_schema_extra={
            "examples": list(HOPSTT_STT_MODELS),
            "allow_custom_input": True,
        },
    )
    language: str = Field(
        default="en",
        description=(
            "Language of the caller: en, es, or auto (auto only for "
            "multilingual models such as nemotron-3.5-streaming)."
        ),
        json_schema_extra={
            "examples": list(HOPSTT_STT_LANGUAGES),
            "model_options": {
                "nemotron-3.5-streaming": list(HOPSTT_STT_LANGUAGES),
                "nemotron-en-streaming": ["en"],
                "voxtral-realtime": list(HOPSTT_STT_LANGUAGES),
            },
        },
    )
    endpoint: str = Field(
        default=HOPSTT_DEFAULT_ENDPOINT,
        description=(
            "HopSTT base URL, or several separated by commas for failover "
            "(e.g. http://10.0.0.5:8790,http://10.0.0.6:8790). When left at "
            "the default, the runtime's HOPSTT_DEFAULT_ENDPOINT is used if set."
        ),
        json_schema_extra={
            "examples": [
                HOPSTT_DEFAULT_ENDPOINT,
                "http://10.0.0.5:8790,http://10.0.0.6:8790",
            ]
        },
    )
    api_key: str | list[str] | None = Field(
        default=None,
        description=(
            "Optional HopSTT bearer token. Leave blank to use the runtime's "
            "HOPSTT_API_KEY."
        ),
    )
    chunk_ms: int = Field(
        default=320,
        description=(
            "Streaming chunk size in ms. Smaller is lower latency, larger "
            "serves more concurrent calls per GPU."
        ),
        json_schema_extra={
            "examples": list(HOPSTT_CHUNK_MS_OPTIONS),
            "advanced": True,
        },
    )
    connect_timeout_s: float = Field(
        default=2.0,
        gt=0,
        le=30,
        description="Seconds to wait for one connection attempt (handshake + ready).",
        json_schema_extra={"advanced": True},
    )
    recovery_deadline_s: float = Field(
        default=5.0,
        gt=0,
        le=60,
        description=(
            "Total seconds to keep reconnecting after a drop before the call "
            "is ended gracefully."
        ),
        json_schema_extra={"advanced": True},
    )
    max_reconnect_attempts: int = Field(
        default=6,
        ge=1,
        le=50,
        description="Maximum connection attempts per outage.",
        json_schema_extra={"advanced": True},
    )
    ttfs_p99_latency: float = Field(
        default=HOPSTT_DEFAULT_TTFS_P99,
        gt=0,
        le=5,
        title="TTFS p99 latency",
        description=(
            "Measured p99 seconds from end of speech to final transcript. "
            "Turn detection waits this long for the transcript."
        ),
        json_schema_extra={"advanced": True},
    )

    @field_validator("chunk_ms")
    @classmethod
    def validate_chunk_ms(cls, v: int) -> int:
        if v not in HOPSTT_CHUNK_MS_OPTIONS:
            raise ValueError(
                f"chunk_ms must be one of {', '.join(map(str, HOPSTT_CHUNK_MS_OPTIONS))}"
            )
        return v

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, v: str) -> str:
        if not [part for part in (v or "").split(",") if part.strip()]:
            raise ValueError("endpoint must contain at least one URL")
        return v.strip()


STTConfig = Annotated[
    Union[
        DeepgramSTTConfiguration,
        CartesiaSTTConfiguration,
        OpenAISTTConfiguration,
        GoogleSTTConfiguration,
        DograhSTTService,
        SpeechmaticsSTTConfiguration,
        SarvamSTTConfiguration,
        SpeachesSTTConfiguration,
        HuggingFaceSTTConfiguration,
        AssemblyAISTTConfiguration,
        GladiaSTTConfiguration,
        AzureSpeechSTTConfiguration,
        SmallestAISTTConfiguration,
        ElevenlabsSTTConfiguration,
        HopSTTSTTConfiguration,
    ],
    Field(discriminator="provider"),
]

###################################################### EMBEDDINGS ########################################################################

OPENAI_EMBEDDING_MODELS = ["text-embedding-3-small"]


@register_embeddings
class OpenAIEmbeddingsConfiguration(BaseEmbeddingsConfiguration):
    model_config = OPENAI_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.OPENAI] = ServiceProviders.OPENAI
    model: str = Field(
        default="text-embedding-3-small",
        description="OpenAI embedding model.",
        json_schema_extra={"examples": OPENAI_EMBEDDING_MODELS},
    )


OPENROUTER_EMBEDDING_MODELS = ["openai/text-embedding-3-small"]


@register_embeddings
class OpenRouterEmbeddingsConfiguration(BaseEmbeddingsConfiguration):
    model_config = OPENROUTER_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.OPENROUTER] = ServiceProviders.OPENROUTER
    model: str = Field(
        default="openai/text-embedding-3-small",
        description="OpenRouter-hosted embedding model slug.",
        json_schema_extra={"examples": OPENROUTER_EMBEDDING_MODELS},
    )

    base_url: str = Field(
        default="https://openrouter.ai/api/v1",
        description="Override only if proxying OpenRouter through your own gateway.",
    )


@register_embeddings
class AzureOpenAIEmbeddingsConfiguration(BaseEmbeddingsConfiguration):
    model_config = AZURE_OPENAI_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.AZURE] = ServiceProviders.AZURE
    model: str = Field(
        default="text-embedding-3-small",
        description=(
            "Azure OpenAI embedding deployment name. The deployment must return "
            "1536-dimensional embeddings."
        ),
        json_schema_extra={
            "examples": AZURE_EMBEDDING_MODELS,
            "allow_custom_input": True,
        },
    )
    endpoint: str = Field(
        description="Azure OpenAI resource endpoint (e.g. https://<resource>.openai.azure.com).",
    )
    api_version: str = Field(
        default="2024-02-15-preview",
        description="Azure OpenAI API version for embeddings.",
    )


DOGRAH_EMBEDDING_MODELS = ["dograh_embedding_v1"]


@register_embeddings
class DograhEmbeddingsConfiguration(BaseEmbeddingsConfiguration):
    model_config = DOGRAH_PROVIDER_MODEL_CONFIG
    provider: Literal[ServiceProviders.DOGRAH] = ServiceProviders.DOGRAH
    model: str = Field(
        default="dograh_embedding_v1",
        description="Dograh-managed embedding model.",
        json_schema_extra={"examples": DOGRAH_EMBEDDING_MODELS},
    )


EmbeddingsConfig = Annotated[
    Union[
        OpenAIEmbeddingsConfiguration,
        OpenRouterEmbeddingsConfiguration,
        AzureOpenAIEmbeddingsConfiguration,
        DograhEmbeddingsConfiguration,
    ],
    Field(discriminator="provider"),
]

ServiceConfig = Annotated[
    Union[LLMConfig, RealtimeConfig, TTSConfig, STTConfig, EmbeddingsConfig],
    Field(discriminator="provider"),
]
