# DeepSeek V4.1 Flash on OpenRouter — staged rollout

Select OpenRouter in the organization's BYOK pipeline LLM settings and
model `deepseek/deepseek-v4.1-flash`. Enter a fresh key via the existing
secret-handling UI. Preserve STT and TTS.

Model defaults: reasoning disabled, latency sorting, strict ZDR and
data-collection denial, eligible same-model provider fallback, 12-second
SDK request timeout (not a full-turn deadline), no SDK retries and no
cross-model fallback. Existing Inception organizations remain unchanged.
Set an approved provider allowlist before sending customer data.

Enabled reasoning modes are experimental: the pinned Pipecat stream
does not round-trip OpenRouter reasoning_details. Do not enable on
live tool workflows until multi-turn continuation is verified or supported.
The output cap affects extraction as well as speech; leave unset until
tested. Provider caching is automatic where supported.

Run local CI or equivalent Woodpecker checks, including targeted OpenRouter
tests. Test real streaming/tool continuation on synthetic inputs, English
and Spanish, interruptions, duplicate actions, and latency to first audio.
Confirm eligible approved ZDR endpoints and costs. Never replay a partially
spoken turn or repeat an executed tool.

Deploy the exact approved API revision via the guarded Hopwhistle cutover
script after draining calls. Do not replace unrelated UI or services.
Activate a pilot workflow first and retain rollback config/image.
No provider credential is included.
