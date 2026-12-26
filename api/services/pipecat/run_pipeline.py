import asyncio
import time
from typing import Optional

from fastapi import HTTPException
from loguru import logger
from pydantic import ValidationError

from api.db import db_client
from api.enums import MuteReason, WorkflowRunMode
from api.schemas.workflow_configurations import (
    DEFAULT_BUFFER_MUTED_SPEECH,
    DEFAULT_MAX_CALL_DURATION_SECONDS,
    DEFAULT_MAX_USER_IDLE_TIMEOUT_SECONDS,
    DEFAULT_PREVENT_REPEATS,
    DEFAULT_PROVISIONAL_VAD_PAUSE_SECS,
    DEFAULT_SMART_TURN_STOP_SECS,
    DEFAULT_SPEAK_DURING_TRANSITION,
    DEFAULT_TURN_START_MIN_WORDS,
    DEFAULT_TURN_START_STRATEGY,
    DTMFConfiguration,
    IdleBehaviorConfiguration,
    ToolFillerConfiguration,
)
from api.services.call_concurrency import call_concurrency
from api.services.configuration.registry import ServiceProviders
from api.services.integrations import (
    IntegrationRuntimeContext,
    create_runtime_sessions,
)
from api.services.pipecat.active_calls import (
    register_active_call as register_worker_active_call,
)
from api.services.pipecat.active_calls import (
    unregister_active_call as unregister_worker_active_call,
)
from api.services.pipecat.audio_config import AudioConfig, create_audio_config
from api.services.pipecat.call_hygiene import (
    AssistantTurnGuard,
    MachineAnswerGuard,
    resolve_call_hygiene,
)
from api.services.pipecat.dtmf import DTMF_CONTEXT_KEY, DTMFCaptureProcessor
from api.services.pipecat.event_handlers import (
    register_audio_data_handler,
    register_event_handlers,
)
from api.services.pipecat.in_memory_buffers import InMemoryLogsBuffer
from api.services.pipecat.muted_speech_buffer import MutedSpeechBufferProcessor
from api.services.pipecat.output_gate import ConversationOutputGate
from api.services.pipecat.pipeline_builder import (
    build_pipeline,
    build_realtime_pipeline,
    create_pipeline_components,
    create_pipeline_task,
)
from api.services.pipecat.pipeline_engine_callbacks_processor import (
    PipelineEngineCallbacksProcessor,
)
from api.services.pipecat.pipeline_metrics_aggregator import PipelineMetricsAggregator
from api.services.pipecat.pre_call_fetch import execute_pre_call_fetch
from api.services.pipecat.realtime_feedback_events import (
    build_node_transition_event,
)
from api.services.pipecat.realtime_feedback_observer import (
    RealtimeFeedbackObserver,
    register_turn_log_handlers,
)
from api.services.pipecat.recording_audio_cache import (
    create_recording_audio_fetcher,
    warm_recording_cache,
)
from api.services.pipecat.recording_router_processor import RecordingRouterProcessor
from api.services.pipecat.repeat_guard import RepeatGuard
from api.services.pipecat.service_factory import (
    create_llm_service,
    create_llm_service_from_provider,
    create_realtime_llm_service,
    create_stt_service,
    create_tts_service,
    stt_uses_external_turns,
)
from api.services.pipecat.tracing_config import (
    ensure_tracing,
)
from api.services.pipecat.transcript_log_coordinator import TranscriptLogCoordinator
from api.services.pipecat.transport_setup import create_webrtc_transport
from api.services.pipecat.worker_runner import run_pipeline_worker
from api.services.pipecat.ws_sender_registry import get_ws_sender
from api.services.telephony import registry as telephony_registry
from api.services.voice_routing.accent_voices import (
    accent_runtime_configuration,
    apply_local_accent_voice,
    local_accent_enabled,
)
from api.services.workflow.dto import ReactFlowDTO
from api.services.workflow.pipecat_engine import PipecatEngine
from api.services.workflow.workflow_graph import WorkflowGraph
from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.extensions.voicemail.voicemail_detector import VoicemailDetector
from pipecat.frames.frames import (
    BotSpeakingFrame,
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
)
from pipecat.processors.aggregators.llm_response_universal import (
    LLMAssistantAggregatorParams,
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.turns.user_mute import (
    CallbackUserMuteStrategy,
    FunctionCallUserMuteStrategy,
    MuteUntilFirstBotCompleteUserMuteStrategy,
)
from pipecat.turns.user_start import (
    ExternalUserTurnStartStrategy,
    MinWordsUserTurnStartStrategy,
    ProvisionalVADUserTurnStartStrategy,
)
from pipecat.turns.user_start.transcription_user_turn_start_strategy import (
    TranscriptionUserTurnStartStrategy,
)
from pipecat.turns.user_start.vad_user_turn_start_strategy import (
    VADUserTurnStartStrategy,
)
from pipecat.turns.user_stop import (
    ExternalUserTurnStopStrategy,
    SpeechTimeoutUserTurnStopStrategy,
    TurnAnalyzerUserTurnStopStrategy,
)
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.utils.enums import EndTaskReason, RealtimeFeedbackType
from pipecat.utils.run_context import set_current_org_id, set_current_run_id

# Setup tracing if enabled
ensure_tracing()

DEFAULT_USER_TURN_STOP_TIMEOUT = 5.0
EXTERNAL_TURN_USER_STOP_TIMEOUT = 30.0


def _resolve_user_turn_stop_timeout(
    run_configs: dict, *, uses_external_turns: bool
) -> float:
    if "user_turn_stop_timeout" in run_configs:
        return float(run_configs["user_turn_stop_timeout"])
    if uses_external_turns:
        return EXTERNAL_TURN_USER_STOP_TIMEOUT
    return DEFAULT_USER_TURN_STOP_TIMEOUT


def _resolve_turn_start_min_words(run_configs: dict) -> int:
    return max(
        1,
        int(run_configs.get("turn_start_min_words", DEFAULT_TURN_START_MIN_WORDS)),
    )


def _resolve_provisional_vad_pause_secs(run_configs: dict) -> float:
    return max(
        0.1,
        float(
            run_configs.get(
                "provisional_vad_pause_secs", DEFAULT_PROVISIONAL_VAD_PAUSE_SECS
            )
        ),
    )


def _maybe_hopstt_shadow_tap(workflow_id, workflow_run_id):
    """HopSTT shadow tap for allow-listed workflows (HOPSTT_SHADOW_*); else None."""
    from api.services.pipecat.hopstt_shadow import HopSTTShadowTap, shadow_enabled_for

    if not shadow_enabled_for(workflow_id):
        return None
    logger.info(f"HopSTT shadow enabled for workflow {workflow_id}")
    return HopSTTShadowTap(call_id=f"run:{workflow_run_id}")


def _create_non_realtime_user_turn_start_strategies(
    run_configs: dict, *, uses_external_turns: bool
):
    """Return user turn start strategies for non-realtime pipelines."""

    turn_start_strategy = run_configs.get(
        "turn_start_strategy", DEFAULT_TURN_START_STRATEGY
    )

    if turn_start_strategy == "min_words":
        return [
            MinWordsUserTurnStartStrategy(
                min_words=_resolve_turn_start_min_words(run_configs)
            )
        ]

    if turn_start_strategy == "provisional_vad":
        return [
            ProvisionalVADUserTurnStartStrategy(
                pause_secs=_resolve_provisional_vad_pause_secs(run_configs)
            ),
        ]

    if uses_external_turns:
        # The STT emits its own turn boundaries and owns interruptions. Local
        # VAD is deliberately kept out of the default start strategies: it would
        # win the race on raw voice activity and start the turn before the STT
        # confirms a real turn.
        return [ExternalUserTurnStartStrategy(enable_interruptions=True)]

    return [TranscriptionUserTurnStartStrategy(), VADUserTurnStartStrategy()]


def _create_non_realtime_user_turn_stop_strategies(
    run_configs: dict, *, uses_external_turns: bool
):
    """Return user turn stop strategies for non-realtime pipelines."""

    if uses_external_turns:
        return [ExternalUserTurnStopStrategy()]

    if run_configs.get("turn_stop_strategy") == "turn_analyzer":
        smart_turn_params = SmartTurnParams(
            stop_secs=run_configs.get(
                "smart_turn_stop_secs", DEFAULT_SMART_TURN_STOP_SECS
            )
        )
        return [
            TurnAnalyzerUserTurnStopStrategy(
                turn_analyzer=LocalSmartTurnAnalyzerV3(params=smart_turn_params)
            )
        ]

    return [SpeechTimeoutUserTurnStopStrategy()]


def _vad_params(telephony: bool) -> VADParams:
    if telephony:
        return VADParams(stop_secs=0.65, confidence=0.75, min_volume=0.62)
    return VADParams(stop_secs=0.2)


def _create_realtime_user_turn_config(provider: str, *, telephony: bool = False):
    """Return user turn strategies and optional local VAD for realtime providers."""

    def external_provider_turn_config():
        return (
            UserTurnStrategies(
                start=[ExternalUserTurnStartStrategy()],
                stop=[ExternalUserTurnStopStrategy(wait_for_transcript=False)],
            ),
            None,
        )

    def local_vad_turn_config(*, enable_interruptions: bool):
        return (
            UserTurnStrategies(
                start=[
                    VADUserTurnStartStrategy(enable_interruptions=enable_interruptions)
                ],
                stop=[SpeechTimeoutUserTurnStopStrategy(wait_for_transcript=False)],
            ),
            SileroVADAnalyzer(params=_vad_params(telephony)),
        )

    if provider in {
        ServiceProviders.GOOGLE_REALTIME.value,
        ServiceProviders.GOOGLE_VERTEX_REALTIME.value,
    }:
        # Let Gemini Live own barge-in via its server-side VAD, but keep local
        # Silero VAD for early user-turn start and speaking-state tracking.
        return local_vad_turn_config(enable_interruptions=False)

    if provider in {
        ServiceProviders.OPENAI_REALTIME.value,
        ServiceProviders.OPENAI_LIVE.value,
        ServiceProviders.AZURE_REALTIME.value,
    }:
        # OpenAI-compatible Realtime services already emit speaking-state frames
        # and interruption events from the provider, so the aggregator should
        # follow those external signals rather than run its own local VAD.
        return external_provider_turn_config()
    if provider == ServiceProviders.GROK_REALTIME.value:
        # Grok Voice Agent emits server-side speech-start/stop and
        # interruption signals, so local VAD should stay out of the way.
        return external_provider_turn_config()
    if provider == ServiceProviders.ULTRAVOX_REALTIME.value:
        # Ultravox does not emit user-turn frames, so local VAD supplies
        # lifecycle signals for Dograh observers/controllers.
        return local_vad_turn_config(enable_interruptions=True)

    return local_vad_turn_config(enable_interruptions=True)


def _create_user_mute_strategies(
    engine,
    *,
    realtime_provider: str | None,
    start_allow_interrupt: bool = False,
    telephony: bool = False,
):
    if telephony:
        # The aggregator checks this on every frame, including continuous
        # inbound audio. Never depend on a single bot-stop event to open it.
        last_playback = None
        waiting_since = None
        started = None
        finished = False

        async def greeting_mute(frame):
            nonlocal waiting_since, started, finished, last_playback
            muted = await engine.should_mute_user(frame)
            if finished:
                return muted
            now = time.monotonic()
            if waiting_since is None:
                waiting_since = now
            if isinstance(frame, BotStoppedSpeakingFrame):
                finished = True
                return muted
            if isinstance(frame, BotStartedSpeakingFrame):
                if started is not None:
                    finished = True
                    return muted
                started = now
            if isinstance(frame, (BotStartedSpeakingFrame, BotSpeakingFrame)):
                last_playback = now
            if started is None:
                # GPT-Live may wait for caller audio before it speaks.
                return muted or (
                    realtime_provider != ServiceProviders.OPENAI_LIVE.value
                    and now - waiting_since < 2.0
                )
            if now - started < 1.5:
                return True
            # Honor long, non-interruptible greetings while the transport
            # emits playback heartbeats. Recover if the stop frame was lost.
            if (
                now - last_playback >= 2.0
                and engine.get_mute_reason() == MuteReason.NO_INTERRUPT
            ):
                return False
            return muted

        return [
            FunctionCallUserMuteStrategy(),
            CallbackUserMuteStrategy(should_mute_callback=greeting_mute),
        ]
    strategies = [
        FunctionCallUserMuteStrategy(),
        CallbackUserMuteStrategy(should_mute_callback=engine.should_mute_user),
    ]
    # GPT-Live owns turn-taking and only hears the caller through the audio we
    # forward. Muting the caller until the bot's first turn would leave the
    # call silent whenever the model waits for the caller to speak first.
    #
    # Outside telephony a start node with allow_interrupt=True has opted in to being talked over,
    # so the caller's first words ("Hello?") must be a live turn that the start
    # node answers, not text muted and replayed after the greeting.
    if (
        realtime_provider != ServiceProviders.OPENAI_LIVE.value
        and not start_allow_interrupt
    ):
        strategies.insert(0, MuteUntilFirstBotCompleteUserMuteStrategy())
    return strategies


async def run_pipeline_telephony(
    websocket,
    *,
    provider_name: str,
    workflow_id: int,
    workflow_run_id: int,
    organization_id: int,
    call_id: str,
    transport_kwargs: dict,
) -> None:
    """Run a pipeline for any telephony provider."""
    # Register before any async setup so deploy drains see calls that are still
    # resolving DB/config/transport state.
    register_worker_active_call(workflow_run_id)
    try:
        await _run_pipeline_telephony_impl(
            websocket,
            provider_name=provider_name,
            workflow_id=workflow_id,
            workflow_run_id=workflow_run_id,
            organization_id=organization_id,
            call_id=call_id,
            transport_kwargs=transport_kwargs,
        )
    finally:
        try:
            await call_concurrency.unregister_active_call(workflow_run_id)
        finally:
            unregister_worker_active_call(workflow_run_id)


async def _run_pipeline_telephony_impl(
    websocket,
    *,
    provider_name: str,
    workflow_id: int,
    workflow_run_id: int,
    organization_id: int,
    call_id: str,
    transport_kwargs: dict,
) -> None:
    """Run a pipeline for any telephony provider.

    Replaces the previous per-provider run_pipeline_<x> functions. The
    provider's transport factory and audio config are looked up from the
    registry, so adding a new provider requires no changes here.

    Args:
        websocket: The accepted WebSocket from the provider.
        provider_name: Stable identifier of the provider (registry key).
        workflow_id: Workflow being executed.
        workflow_run_id: Workflow run row.
        organization_id: Tenant owning the workflow and the run. Every lookup
            below is scoped by it; the workflow owner is read off the workflow
            row and used only for attribution.
        call_id: Provider call identifier.
        transport_kwargs: Provider-specific kwargs forwarded to the transport
            factory (e.g. stream_sid + call_sid for Twilio).
    """
    logger.debug(f"Running {provider_name} pipeline for workflow_run {workflow_run_id}")
    set_current_run_id(workflow_run_id)

    workflow = await db_client.get_workflow(
        workflow_id, organization_id=organization_id
    )
    if not workflow:
        raise HTTPException(status_code=404, detail="Workflow not found")
    set_current_org_id(workflow.organization_id)

    ambient_noise_config = None
    if workflow.workflow_configurations:
        ambient_noise_config = workflow.workflow_configurations.get(
            "ambient_noise_configuration"
        )

    # The telephony config id is stamped on the workflow run when it's created
    # (test call, campaign dispatch, inbound). Transports use it to load creds
    # from the right config row. Falls back to None for legacy runs (transports
    # then resolve the org's default config).
    workflow_run = await db_client.get_workflow_run(
        workflow_run_id, organization_id=organization_id
    )
    if not workflow_run:
        raise HTTPException(status_code=404, detail="Workflow run not found")
    if workflow_run.workflow_id != workflow_id:
        raise HTTPException(status_code=400, detail="workflow_run_workflow_mismatch")

    telephony_configuration_id = None
    if workflow_run.initial_context:
        telephony_configuration_id = workflow_run.initial_context.get(
            "telephony_configuration_id"
        )

    # Resolve effective org config here so the transport can tune its
    # bot-stopped-speaking fallback based on is_realtime; pass the resolved
    # values into _run_pipeline so it doesn't fetch them again.
    from api.services.configuration.ai_model_configuration import (
        get_effective_ai_model_configuration_for_workflow,
    )

    run_configs = workflow_run.definition.workflow_configurations or {}
    user_config = await get_effective_ai_model_configuration_for_workflow(
        organization_id=workflow.organization_id,
        workflow_configurations=run_configs,
    )
    is_realtime = bool(user_config.is_realtime and user_config.realtime is not None)

    spec = telephony_registry.get(provider_name)
    audio_config = create_audio_config(provider_name)

    transport = await spec.transport_factory(
        websocket,
        workflow_run_id,
        audio_config,
        workflow.organization_id,
        ambient_noise_config=ambient_noise_config,
        telephony_configuration_id=telephony_configuration_id,
        is_realtime=is_realtime,
        **transport_kwargs,
    )

    try:
        await _run_pipeline_impl(
            transport,
            workflow_id,
            workflow_run_id,
            # Attribution only — scoping is driven by organization_id below.
            workflow.user_id,
            audio_config=audio_config,
            workflow_run=workflow_run,
            resolved_user_config=user_config,
            organization_id=organization_id,
            telephony=True,
        )
    except Exception as e:
        logger.error(
            f"[run {workflow_run_id}] Error in {provider_name} pipeline: {e}",
            exc_info=True,
        )
        raise


async def run_pipeline_smallwebrtc(
    webrtc_connection: SmallWebRTCConnection,
    workflow_id: int,
    workflow_run_id: int,
    user_id: int,
    call_context_vars: dict = {},
    user_provider_id: str | None = None,
    organization_id: int | None = None,
) -> None:
    """Run pipeline for WebRTC connections."""
    # Register before any async setup so deploy drains see calls that are still
    # resolving DB/config/transport state.
    register_worker_active_call(workflow_run_id)
    try:
        await _run_pipeline_smallwebrtc_impl(
            webrtc_connection,
            workflow_id,
            workflow_run_id,
            user_id,
            call_context_vars=call_context_vars,
            user_provider_id=user_provider_id,
            organization_id=organization_id,
        )
    finally:
        try:
            await call_concurrency.unregister_active_call(workflow_run_id)
        finally:
            unregister_worker_active_call(workflow_run_id)


async def _run_pipeline_smallwebrtc_impl(
    webrtc_connection: SmallWebRTCConnection,
    workflow_id: int,
    workflow_run_id: int,
    user_id: int,
    call_context_vars: dict = {},
    user_provider_id: str | None = None,
    organization_id: int | None = None,
) -> None:
    """Run pipeline for WebRTC connections"""
    logger.debug(
        f"Running pipeline for WebRTC connection with workflow_id: {workflow_id} and workflow_run_id: {workflow_run_id}"
    )
    set_current_run_id(workflow_run_id)

    workflow_scope = (
        {"organization_id": organization_id}
        if organization_id is not None
        else {"user_id": user_id}
    )

    # Get workflow to extract all pipeline configurations.
    workflow = await db_client.get_workflow(workflow_id, **workflow_scope)

    # Set org context early so tasks created by the transport inherit it
    if workflow:
        set_current_org_id(workflow.organization_id)

    ambient_noise_config = None
    if workflow and workflow.workflow_configurations:
        if "ambient_noise_configuration" in workflow.workflow_configurations:
            ambient_noise_config = workflow.workflow_configurations[
                "ambient_noise_configuration"
            ]

    # Create audio configuration for WebRTC
    audio_config = create_audio_config(WorkflowRunMode.SMALLWEBRTC.value)

    # Resolve workflow_run + effective org config here so the transport can
    # tune its bot-stopped-speaking fallback based on is_realtime. _run_pipeline
    # reuses these via kwargs so we don't fetch twice.
    from api.services.configuration.ai_model_configuration import (
        get_effective_ai_model_configuration_for_workflow,
    )

    workflow_run = await db_client.get_workflow_run(workflow_run_id, **workflow_scope)
    if not workflow_run:
        raise HTTPException(status_code=404, detail="Workflow run not found")
    if workflow_run.workflow_id != workflow_id:
        raise HTTPException(
            status_code=400,
            detail="workflow_run_workflow_mismatch",
        )

    run_configs = (
        (workflow_run.definition.workflow_configurations or {}) if workflow_run else {}
    )
    user_config = await get_effective_ai_model_configuration_for_workflow(
        organization_id=workflow.organization_id if workflow else None,
        workflow_configurations=run_configs,
    )
    is_realtime = bool(user_config.is_realtime and user_config.realtime is not None)

    transport = await create_webrtc_transport(
        webrtc_connection,
        workflow_run_id,
        audio_config,
        ambient_noise_config,
        is_realtime=is_realtime,
    )
    await _run_pipeline_impl(
        transport,
        workflow_id,
        workflow_run_id,
        user_id,
        call_context_vars=call_context_vars,
        audio_config=audio_config,
        user_provider_id=user_provider_id,
        workflow_run=workflow_run,
        resolved_user_config=user_config,
        organization_id=organization_id,
    )


async def _run_pipeline(
    transport,
    workflow_id: int,
    workflow_run_id: int,
    user_id: int,
    call_context_vars: dict = {},
    audio_config: AudioConfig = None,
    user_provider_id: str | None = None,
    workflow_run=None,
    resolved_user_config=None,
    organization_id: int | None = None,
) -> None:
    """Run the pipeline with active-call drain accounting."""
    register_worker_active_call(workflow_run_id)
    try:
        await _run_pipeline_impl(
            transport,
            workflow_id,
            workflow_run_id,
            user_id,
            call_context_vars=call_context_vars,
            audio_config=audio_config,
            user_provider_id=user_provider_id,
            workflow_run=workflow_run,
            resolved_user_config=resolved_user_config,
            organization_id=organization_id,
        )
    finally:
        try:
            await call_concurrency.unregister_active_call(workflow_run_id)
        finally:
            unregister_worker_active_call(workflow_run_id)
            # Frees an AssemblyAI platform stream slot even if the pipeline
            # never reached the STT's own stop (idempotent).
            from api.services.pipecat.assemblyai_usage import (
                release_platform_session,
            )

            await release_platform_session(f"run:{workflow_run_id}")


async def _run_pipeline_impl(
    transport,
    workflow_id: int,
    workflow_run_id: int,
    user_id: int,
    call_context_vars: dict = {},
    audio_config: AudioConfig = None,
    user_provider_id: str | None = None,
    workflow_run=None,
    resolved_user_config=None,
    organization_id: int | None = None,
    telephony: bool = False,
) -> None:
    """
    Run the pipeline with the given transport and configuration

    Args:
        transport: The transport to use for the pipeline
        workflow_id: The ID of the workflow
        workflow_run_id: The ID of the workflow run
        user_id: The ID of the user
        workflow_run: Pre-fetched workflow run row. Fetched here if None.
        resolved_user_config: Organization model configuration with workflow
            model_overrides already applied. Fetched and resolved here if None.
    """
    workflow_scope = (
        {"organization_id": organization_id}
        if organization_id is not None
        else {"user_id": user_id}
    )

    if workflow_run is None:
        workflow_run = await db_client.get_workflow_run(
            workflow_run_id, **workflow_scope
        )
    if not workflow_run:
        raise HTTPException(status_code=404, detail="Workflow run not found")
    if workflow_run.workflow_id != workflow_id:
        raise HTTPException(
            status_code=400,
            detail="workflow_run_workflow_mismatch",
        )

    # If the workflow run is already completed, we don't need to run it again
    if workflow_run.is_completed:
        raise HTTPException(status_code=400, detail="Workflow run already completed")

    merged_call_context_vars = dict(workflow_run.initial_context or {})
    from api.services.embed_server_sessions import configured_quantum_workflow

    if configured_quantum_workflow(workflow_id):
        if (
            merged_call_context_vars.get("quantum_internal_session") is not True
            or merged_call_context_vars.get("quantum_connection_claimed") is not True
            or workflow_run.mode != "smallwebrtc"
        ):
            raise HTTPException(
                status_code=403,
                detail="Internal workflow requires delegated WebRTC session",
            )
    else:
        merged_call_context_vars.pop("quantum_internal_session", None)
        merged_call_context_vars.pop("quantum_connection_claimed", None)
        call_context_vars = {
            k: v
            for k, v in (call_context_vars or {}).items()
            if k not in {"quantum_internal_session", "quantum_connection_claimed"}
        }
    # If there is some extra call_context_vars, fold them in. Persistence
    # happens once below, after runtime_configuration is also resolved.
    # Server-bound internal sessions never accept browser context overrides.
    if call_context_vars and not merged_call_context_vars.get(
        "quantum_internal_session"
    ):
        merged_call_context_vars = {**merged_call_context_vars, **call_context_vars}

    # Get workflow for metadata (name, organization_id, call_disposition_codes)
    workflow = await db_client.get_workflow(workflow_id, **workflow_scope)
    if not workflow:
        raise HTTPException(status_code=404, detail="Workflow not found")

    # Use the run's pinned definition for graph + configs (not the workflow's current)
    run_definition = workflow_run.definition
    run_workflow_json = run_definition.workflow_json
    run_configs = run_definition.workflow_configurations or {}

    # Extract configurations from the version's workflow_configurations
    max_call_duration_seconds = DEFAULT_MAX_CALL_DURATION_SECONDS
    max_user_idle_timeout = DEFAULT_MAX_USER_IDLE_TIMEOUT_SECONDS
    keyterms = None  # Dictionary words for STT boosting
    transcript_config = run_configs.get("transcript_configuration") or {}
    include_transcript_end_timestamps = bool(
        transcript_config.get("include_end_timestamps", False)
    )

    if run_configs:
        if "max_call_duration" in run_configs:
            max_call_duration_seconds = run_configs["max_call_duration"]

        if "max_user_idle_timeout" in run_configs:
            max_user_idle_timeout = run_configs["max_user_idle_timeout"]

        if "dictionary" in run_configs:
            dictionary = run_configs["dictionary"]
            if dictionary and isinstance(dictionary, str):
                keyterms = [
                    term.strip() for term in dictionary.split(",") if term.strip()
                ]

        # Opt-in per-workflow vocabulary presets (e.g. "insurance"), added
        # after the workflow's own dictionary words.
        from api.services.pipecat.stt_keyterm_presets import keyterms_for_presets

        preset_terms = keyterms_for_presets(run_configs.get("stt_keyterm_presets"))
        if preset_terms:
            keyterms = (keyterms or []) + preset_terms

    # Resolve model overrides from the version onto global org config (skip
    # when the caller already resolved it).
    if resolved_user_config is None:
        from api.services.configuration.ai_model_configuration import (
            get_effective_ai_model_configuration_for_workflow,
        )

        user_config = await get_effective_ai_model_configuration_for_workflow(
            organization_id=workflow.organization_id,
            workflow_configurations=run_configs,
        )
    else:
        user_config = resolved_user_config

    from api.services.managed_model_services import (
        MPS_CORRELATION_ID_CONTEXT_KEY,
        ensure_mps_correlation_id,
    )

    mps_correlation_id = await ensure_mps_correlation_id(
        ai_model_config=user_config,
        workflow_run_id=workflow_run_id,
        initial_context=merged_call_context_vars,
    )
    if mps_correlation_id:
        merged_call_context_vars[MPS_CORRELATION_ID_CONTEXT_KEY] = mps_correlation_id

    # Application-owned gate for AI conversational output (media playback and
    # terminal tool chains suppress it; see output_gate.py).
    output_gate = ConversationOutputGate()

    # Detect realtime mode (speech-to-speech services like OpenAI Realtime, Gemini Live)
    is_realtime = user_config.is_realtime and user_config.realtime is not None

    accent_pick = None

    # Create services based on user configuration
    if is_realtime:
        llm = create_realtime_llm_service(
            user_config, audio_config, output_gate=output_gate
        )
        stt = None
        tts = None
        # Realtime services don't implement run_inference, so create a
        # separate text LLM for variable extraction and other out-of-band
        # inference calls.
        inference_llm = create_llm_service(
            user_config,
            correlation_id=mps_correlation_id,
        )
    else:
        # Platform STT default (AssemblyAI): decided once, at call start.
        from api.services.pipecat.assemblyai_rollout import plan_call_stt

        stt_plan = await plan_call_stt(
            user_config,
            organization_id=workflow.organization_id,
            workflow_id=workflow_id,
            workflow_run_id=workflow_run_id,
            run_configs=run_configs,
            initial_context=merged_call_context_vars,
        )
        user_config = stt_plan.user_config
        if user_config.stt is not None and (
            user_config.stt.provider == ServiceProviders.HOPSTT.value
        ):
            # Off unless HOPSTT_PAID_FALLBACK_* is configured; call start only.
            from api.services.pipecat.hopstt_fallback import (
                apply_hopstt_paid_fallback,
            )

            user_config = await apply_hopstt_paid_fallback(
                user_config, organization_id=workflow.organization_id
            )
        try:
            stt = create_stt_service(
                user_config,
                audio_config,
                keyterms=keyterms,
                correlation_id=mps_correlation_id,
                assemblyai_usage=stt_plan.usage,
            )
        except Exception:
            if stt_plan.usage is not None:
                await stt_plan.usage.finish()
            raise
        # Agents with Local Accent Voice on answer in the Fish clone of the
        # prospect's regional accent; resolved before the Fish TTS is built.
        user_config, accent_pick = apply_local_accent_voice(
            user_config,
            merged_call_context_vars,
            enabled=local_accent_enabled(run_configs),
            workflow_run_id=workflow_run_id,
        )
        tts = create_tts_service(
            user_config,
            audio_config,
            correlation_id=mps_correlation_id,
        )
        llm = create_llm_service(user_config, correlation_id=mps_correlation_id)
        inference_llm = None

    # Stamp the providers/models actually resolved for this run onto
    # initial_context so they're available for post-call analytics
    # (model_overrides may have shifted them away from the org-level
    # user_config).
    if is_realtime:
        # llm_* refers to the side-channel text LLM (variable extraction,
        # voicemail detection); realtime_* is the speech-to-speech service.
        runtime_configuration = {
            "realtime_provider": user_config.realtime.provider,
            "realtime_model": user_config.realtime.model,
            "llm_provider": user_config.llm.provider,
            "llm_model": user_config.llm.model,
        }
    else:
        runtime_configuration = {
            "stt_provider": user_config.stt.provider,
            "stt_model": user_config.stt.model,
            "stt_selection": stt_plan.selection,
            "stt_selection_reason": stt_plan.reason,
            "stt_source": stt_plan.classification,
            "tts_provider": user_config.tts.provider,
            "tts_model": user_config.tts.model,
            "tts_voice": getattr(user_config.tts, "voice", None),
            "llm_provider": user_config.llm.provider,
            "llm_model": user_config.llm.model,
            **accent_runtime_configuration(accent_pick),
        }
    merged_call_context_vars = {
        **merged_call_context_vars,
        "runtime_configuration": runtime_configuration,
    }
    await db_client.update_workflow_run(
        workflow_run_id, initial_context=merged_call_context_vars
    )

    workflow_graph = WorkflowGraph(
        ReactFlowDTO.model_validate(run_workflow_json),
        skip_instance_constraints_for={"trigger"},
    )

    # Pre-call fetch: fire early so it runs concurrently with remaining setup
    pre_call_fetch_task = None
    start_node = workflow_graph.nodes.get(workflow_graph.start_node_id)
    if (
        start_node
        and start_node.pre_call_fetch_enabled
        and start_node.pre_call_fetch_url
    ):
        logger.info(
            f"Pre-call fetch enabled for workflow run {workflow_run_id}, "
            f"firing request to {start_node.pre_call_fetch_url}"
        )
        pre_call_fetch_task = asyncio.create_task(
            execute_pre_call_fetch(
                url=start_node.pre_call_fetch_url,
                credential_uuid=start_node.pre_call_fetch_credential_uuid,
                call_context_vars=merged_call_context_vars,
                workflow_id=workflow_id,
                organization_id=workflow.organization_id,
            )
        )

    # Create in-memory logs buffer early so it can be used by engine callbacks
    in_memory_logs_buffer = InMemoryLogsBuffer(workflow_run_id)

    # Create node transition callback (always logs to buffer, optionally streams to WS)
    ws_sender = get_ws_sender(workflow_run_id)

    async def send_node_transition(
        node_id: str,
        node_name: str,
        previous_node_id: Optional[str],
        previous_node_name: Optional[str],
        allow_interrupt: bool = False,
    ) -> None:
        """Send node transition event to logs buffer and optionally via WebSocket."""
        # Update current node on the buffer so subsequent events are tagged
        in_memory_logs_buffer.set_current_node(node_id, node_name)

        message = build_node_transition_event(
            node_id=node_id,
            node_name=node_name,
            previous_node_id=previous_node_id,
            previous_node_name=previous_node_name,
            allow_interrupt=allow_interrupt,
        )
        # Send via WebSocket if available
        if ws_sender:
            try:
                await ws_sender({**message, "node_id": node_id, "node_name": node_name})
            except Exception as e:
                logger.debug(f"Failed to send node transition via WebSocket: {e}")

        # Always log to in-memory buffer (node_id/node_name injected by buffer's append)
        try:
            await in_memory_logs_buffer.append(message)
        except Exception as e:
            logger.error(f"Failed to append node transition to logs buffer: {e}")

    node_transition_callback = send_node_transition

    # Extract embeddings configuration from user config
    embeddings_api_key = None
    embeddings_model = None
    embeddings_base_url = None
    embeddings_provider = None
    embeddings_endpoint = None
    embeddings_api_version = None
    if user_config and user_config.embeddings:
        from api.services.configuration.ai_model_configuration import (
            apply_managed_embeddings_base_url,
        )

        embeddings_api_key = user_config.embeddings.api_key
        embeddings_model = user_config.embeddings.model
        embeddings_provider = getattr(user_config.embeddings, "provider", None)
        embeddings_base_url = apply_managed_embeddings_base_url(
            provider=embeddings_provider,
            base_url=getattr(user_config.embeddings, "base_url", None),
        )
        embeddings_endpoint = getattr(user_config.embeddings, "endpoint", None)
        embeddings_api_version = getattr(user_config.embeddings, "api_version", None)

    # Check if the workflow has any active recordings so the engine can
    # include recording response mode instructions in all node prompts.
    has_recordings = await db_client.has_active_recordings(workflow.organization_id)

    context_compaction_enabled = (workflow.workflow_configurations or {}).get(
        "context_compaction_enabled", False
    )
    # Context compaction doesn't apply in realtime mode: the speech-to-speech
    # service manages its own conversation state server-side.
    if is_realtime and context_compaction_enabled:
        logger.info("Disabling context_compaction_enabled for realtime workflow run")
        context_compaction_enabled = False

    try:
        tool_filler = ToolFillerConfiguration.model_validate(
            run_configs.get("tool_filler") or {}
        )
    except ValidationError as e:
        logger.warning(f"Invalid tool_filler configuration, using defaults: {e}")
        tool_filler = ToolFillerConfiguration()

    # The guards sit around STT and the text LLM, neither of which exists in a
    # speech-to-speech pipeline. CALL_HYGIENE_ENABLED=false turns them off
    # deployment-wide.
    call_hygiene, call_hygiene_active = resolve_call_hygiene(
        run_configs, is_realtime=is_realtime
    )
    first_response_timeout = (
        call_hygiene.first_response_timeout_seconds if call_hygiene_active else None
    )
    prevent_repeats = bool(run_configs.get("prevent_repeats", DEFAULT_PREVENT_REPEATS))

    engine = PipecatEngine(
        output_gate=output_gate,
        llm=llm,
        inference_llm=inference_llm,
        workflow=workflow_graph,
        call_context_vars=merged_call_context_vars,
        workflow_run_id=workflow_run_id,
        node_transition_callback=node_transition_callback,
        embeddings_api_key=embeddings_api_key,
        embeddings_model=embeddings_model,
        embeddings_base_url=embeddings_base_url,
        embeddings_provider=embeddings_provider,
        embeddings_endpoint=embeddings_endpoint,
        embeddings_api_version=embeddings_api_version,
        has_recordings=has_recordings,
        context_compaction_enabled=context_compaction_enabled,
        tool_filler=tool_filler,
        speak_during_transition=bool(
            run_configs.get("speak_during_transition", DEFAULT_SPEAK_DURING_TRANSITION)
        ),
        prevent_repeats=prevent_repeats,
        send_dtmf_enabled=bool(
            (run_configs.get("dtmf") or {}).get("send_enabled", False)
        ),
        llm_provider=user_config.llm.provider if user_config.llm else None,
        # Every call on this workflow version shares a system prompt and tool
        # set per node, so they can share a prompt cache.
        prompt_cache_namespace=(
            f"dograh:{workflow.organization_id}:{workflow_run.definition_id}"
            if getattr(workflow_run, "definition_id", None) is not None
            else None
        ),
    )

    # Create pipeline components
    audio_buffer, context = create_pipeline_components(audio_config)

    integration_runtime_sessions = create_runtime_sessions(
        IntegrationRuntimeContext(
            workflow_run_id=workflow_run_id,
            workflow_run=workflow_run,
            workflow_graph=workflow_graph,
            run_definition=run_definition,
            user_config=user_config,
            is_realtime=is_realtime,
            context_messages_provider=lambda: context.messages,
        )
    )

    # Set the context, audio_config, and audio_buffer after creation
    engine.set_context(context)
    engine.set_audio_config(audio_config)
    if stt is not None and hasattr(stt, "set_node_name_provider"):
        # AssemblyAI agent_context names the workflow step being answered.
        stt.set_node_name_provider(lambda: engine.current_node_name)

    assistant_params = LLMAssistantAggregatorParams(
        correct_aggregation_callback=engine.create_aggregation_correction_callback(),
    )

    user_mute_strategies = _create_user_mute_strategies(
        engine,
        realtime_provider=user_config.realtime.provider if is_realtime else None,
        telephony=telephony,
        start_allow_interrupt=bool(
            workflow_graph.nodes[workflow_graph.start_node_id].allow_interrupt
        ),
    )

    # Configure turn strategies based on STT provider, model, and workflow configuration
    if is_realtime:
        uses_external_turns = False
        # Realtime services still need user-turn tracking even when the model
        # itself owns speech generation and interruption behavior.
        user_turn_strategies, user_vad_analyzer = _create_realtime_user_turn_config(
            user_config.realtime.provider, telephony=telephony
        )
    else:
        user_vad_analyzer = SileroVADAnalyzer(params=_vad_params(telephony))
        # Some STT services emit their own turn boundaries, so the aggregator
        # follows those external signals. Other models use configurable turn
        # detection.
        uses_external_turns = stt_uses_external_turns(user_config)
        user_turn_start_strategies = _create_non_realtime_user_turn_start_strategies(
            run_configs,
            uses_external_turns=uses_external_turns,
        )
        turn_start_strategy = run_configs.get(
            "turn_start_strategy", DEFAULT_TURN_START_STRATEGY
        )
        logger.info(
            f"[run {workflow_run_id}] Non-realtime interrupt strategy "
            f"requested={turn_start_strategy} "
            f"uses_external_turns={uses_external_turns}"
        )

        user_turn_stop_strategies = _create_non_realtime_user_turn_stop_strategies(
            run_configs,
            uses_external_turns=uses_external_turns,
        )
        user_turn_strategies = UserTurnStrategies(
            start=user_turn_start_strategies,
            stop=user_turn_stop_strategies,
        )

    user_turn_stop_timeout = _resolve_user_turn_stop_timeout(
        run_configs,
        uses_external_turns=uses_external_turns,
    )

    user_params = LLMUserAggregatorParams(
        user_turn_strategies=user_turn_strategies,
        user_mute_strategies=user_mute_strategies,
        user_turn_stop_timeout=user_turn_stop_timeout,
        # A caller who has never spoken gets the short first-response timeout;
        # the idle handler restores max_user_idle_timeout on their first turn.
        user_idle_timeout=first_response_timeout or max_user_idle_timeout,
        vad_analyzer=user_vad_analyzer,
    )
    context_aggregator = LLMContextAggregatorPair(
        context,
        assistant_params=assistant_params,
        user_params=user_params,
        realtime_service_mode=is_realtime,
    )

    # Create usage metrics aggregator with engine's callback
    pipeline_engine_callback_processor = PipelineEngineCallbacksProcessor(
        max_call_duration_seconds=max_call_duration_seconds,
        max_duration_end_task_callback=engine.create_max_duration_callback(),
        generation_started_callback=engine.create_generation_started_callback(),
        llm_text_frame_callback=engine.handle_llm_text_frame,
    )

    pipeline_metrics_aggregator = PipelineMetricsAggregator()

    user_context_aggregator = context_aggregator.user()
    assistant_context_aggregator = context_aggregator.assistant()

    # Register user idle event handlers. The nudge ladder is workflow config;
    # a malformed block falls back to the built-in ladder rather than failing
    # the call.
    try:
        idle_behavior = IdleBehaviorConfiguration.model_validate(
            run_configs.get("idle_behavior") or {}
        )
    except ValidationError as e:
        logger.warning(f"Invalid idle_behavior configuration, using defaults: {e}")
        idle_behavior = IdleBehaviorConfiguration()
    user_idle_handler = engine.create_user_idle_handler(
        idle_behavior,
        base_timeout=max_user_idle_timeout,
        call_hygiene=call_hygiene if call_hygiene_active else None,
    )

    @user_context_aggregator.event_handler("on_user_turn_idle")
    async def on_user_turn_idle(aggregator):
        await user_idle_handler.handle_idle(aggregator)

    @user_context_aggregator.event_handler("on_user_turn_started")
    async def on_user_turn_started(aggregator, strategy):
        engine.mark_caller_turn_started()
        await user_idle_handler.reset()

    # Hold caller speech that the aggregator would drop while muted (a
    # no-interrupt node, a transition line, a running tool call) and replay it
    # once they're unmuted. Realtime pipelines have no STT stage above the
    # aggregator to intercept, so this is non-realtime only.
    muted_speech_buffer = None
    if not is_realtime and run_configs.get(
        "buffer_muted_speech", DEFAULT_BUFFER_MUTED_SPEECH
    ):

        async def _log_replayed_speech(text: str) -> None:
            """Record replayed speech in the transcript the aggregator never saw."""
            try:
                await in_memory_logs_buffer.append(
                    {
                        "type": RealtimeFeedbackType.USER_TRANSCRIPTION.value,
                        # "final" is what marks a transcription as a complete
                        # caller utterance. Without it the transcript artifact,
                        # the transcript_text search column and the
                        # user_speech call tag all skip this event, so speech
                        # the caller actually said would be missing from every
                        # one of them.
                        "payload": {
                            "text": text,
                            "final": True,
                            "replayed_from_muted_speech": True,
                        },
                    }
                )
            except Exception as e:
                logger.error(f"Failed to log replayed muted speech: {e}")

        muted_speech_buffer = MutedSpeechBufferProcessor(
            is_muted=lambda: bool(
                getattr(user_context_aggregator, "_user_is_muted", False)
            ),
            mute_reason=engine.get_mute_reason,
            suppress_generation=engine.is_transition_in_progress,
            generation_count=engine.get_generation_count,
            on_replay=_log_replayed_speech,
            on_capture=user_idle_handler.mark_user_spoke,
        )

    # Keypad handling. Capture is on by default — a caller who presses keys
    # instead of speaking is otherwise ignored entirely. Realtime pipelines
    # run their own audio path, but capture still works there because the
    # frames come from the transport, not the STT stage.
    try:
        dtmf_configuration = DTMFConfiguration.model_validate(
            run_configs.get("dtmf") or {}
        )
    except ValidationError as e:
        logger.warning(f"Invalid dtmf configuration, using defaults: {e}")
        dtmf_configuration = DTMFConfiguration()

    dtmf_capture = None
    if dtmf_configuration.capture_enabled:

        async def _record_dtmf_entry(entry: str) -> None:
            entries = engine._gathered_context.setdefault(DTMF_CONTEXT_KEY, [])
            entries.append(entry)

        dtmf_capture = DTMFCaptureProcessor(
            on_entry=_record_dtmf_entry,
            interdigit_timeout=dtmf_configuration.interdigit_timeout_seconds,
            max_digits=dtmf_configuration.max_digits,
        )

    machine_answer_guard = None
    assistant_turn_guard = None
    if call_hygiene_active:

        async def _log_guard_dropped_speech(text: str) -> None:
            """Record caller speech the guard swallowed in the transcript."""
            try:
                await in_memory_logs_buffer.append(
                    {
                        "type": RealtimeFeedbackType.USER_TRANSCRIPTION.value,
                        # "final" marks a complete caller utterance; without it
                        # the transcript artifact skips the event.
                        "payload": {
                            "text": text,
                            "final": True,
                            "dropped_by_call_hygiene": True,
                        },
                    }
                )
            except Exception as e:
                logger.error(f"Failed to log call hygiene dropped speech: {e}")

        machine_answer_guard = MachineAnswerGuard(
            engine,
            call_hygiene,
            on_dropped_transcription=_log_guard_dropped_speech,
            # Deliver screener instructions below the voicemail detector so
            # its classifier never sees them.
            inject_context_frame=user_context_aggregator.queue_frame,
        )
        assistant_turn_guard = AssistantTurnGuard(engine, call_hygiene)

    # Speech-to-speech models speak their own audio, so there is no text
    # stream to hold back; the prompt rules still apply there.
    repeat_guard = None
    if prevent_repeats and not is_realtime:
        repeat_guard = RepeatGuard(
            engine, inject_context_frame=user_context_aggregator.queue_frame
        )

    voicemail_detector = None
    recording_router = None

    # Create recording audio fetcher (used by recording router, audio greetings,
    # and audio transition speech)
    fetch_audio = create_recording_audio_fetcher(
        organization_id=workflow.organization_id,
        pipeline_sample_rate=audio_config.pipeline_sample_rate,
    )
    engine.set_fetch_recording_audio(fetch_audio)

    voicemail_config = (workflow.workflow_configurations or {}).get(
        "voicemail_detection", {}
    )
    if is_realtime and voicemail_config.get("enabled", False):
        logger.info(
            f"Disabling voicemail detection for realtime workflow run {workflow_run_id}"
        )
    if voicemail_config.get("enabled", False) and not is_realtime:
        logger.info(f"Voicemail detection enabled for workflow run {workflow_run_id}")
        # Create a separate LLM instance for the voicemail sub-pipeline
        # (can't share with main pipeline as it would mess up frame linking)
        if voicemail_config.get("use_workflow_llm", True):
            voicemail_llm = create_llm_service(
                user_config,
                correlation_id=mps_correlation_id,
            )
        else:
            voicemail_llm = create_llm_service_from_provider(
                provider=voicemail_config.get("provider", "openai"),
                model=voicemail_config.get("model", "gpt-4.1"),
                api_key=voicemail_config.get("api_key", ""),
            )

        long_speech_timeout = voicemail_config.get("long_speech_timeout", 8.0)
        custom_system_prompt = voicemail_config.get("system_prompt") or None

        voicemail_detector = VoicemailDetector(
            llm=voicemail_llm,
            long_speech_timeout=long_speech_timeout,
            custom_system_prompt=custom_system_prompt,
        )

        # Register event handler to end task when voicemail is detected
        @voicemail_detector.event_handler("on_voicemail_detected")
        async def _on_voicemail_detected(_processor):
            logger.info(f"Voicemail detected for workflow run {workflow_run_id}")
            await engine.end_call_with_reason(
                reason=EndTaskReason.VOICEMAIL_DETECTED.value,
                abort_immediately=True,
            )

    # Recording router is only meaningful in non-realtime mode (it routes between
    # pre-recorded audio playback and dynamic TTS; realtime LLMs produce audio
    # directly).
    if not is_realtime and has_recordings:
        recording_router = RecordingRouterProcessor(
            audio_sample_rate=audio_config.pipeline_sample_rate,
            fetch_recording_audio=fetch_audio,
        )
        # Warm the recording cache in the background so audio is ready
        # before the first playback request.
        asyncio.create_task(
            warm_recording_cache(
                organization_id=workflow.organization_id,
                pipeline_sample_rate=audio_config.pipeline_sample_rate,
            )
        )

    # Build the pipeline
    if is_realtime:
        pipeline = build_realtime_pipeline(
            transport,
            llm,
            audio_buffer,
            user_context_aggregator,
            assistant_context_aggregator,
            pipeline_engine_callback_processor,
            pipeline_metrics_aggregator,
            voicemail_detector=voicemail_detector,
            dtmf_capture=dtmf_capture,
        )
    else:
        pipeline = build_pipeline(
            transport,
            stt,
            audio_buffer,
            llm,
            tts,
            user_context_aggregator,
            assistant_context_aggregator,
            pipeline_engine_callback_processor,
            pipeline_metrics_aggregator,
            voicemail_detector=voicemail_detector,
            recording_router=recording_router,
            muted_speech_buffer=muted_speech_buffer,
            dtmf_capture=dtmf_capture,
            machine_answer_guard=machine_answer_guard,
            assistant_turn_guard=assistant_turn_guard,
            output_gate=output_gate,
            repeat_guard=repeat_guard,
            shadow_tap=_maybe_hopstt_shadow_tap(workflow_id, workflow_run_id),
        )

    # Create pipeline task with audio configuration
    task = create_pipeline_task(pipeline, workflow_run_id, audio_config)
    transcript_log_coordinator = TranscriptLogCoordinator(in_memory_logs_buffer)
    if task.turn_tracking_observer is None:
        raise RuntimeError("Transcript logging requires turn tracking to be enabled")
    transcript_log_coordinator.attach_turn_tracking_observer(
        task.turn_tracking_observer
    )

    for runtime_session in integration_runtime_sessions:
        runtime_session.attach(task)
        logger.info(
            "[integrations] attached runtime session '{}' for workflow run {}",
            runtime_session.name,
            workflow_run_id,
        )

    # Now set the task and transport output on the engine
    engine.set_task(task)
    engine.set_transport_output(transport.output())

    # Initialize the engine to set the initial context with
    # System Prompt and Tools
    await engine.initialize()

    # Add real-time feedback observer (always logs to buffer, streams to WS if available)
    feedback_observer = RealtimeFeedbackObserver(
        ws_sender=ws_sender,
        logs_buffer=in_memory_logs_buffer,
    )
    task.add_observer(feedback_observer)

    # Register latency observer to log user-to-bot response latency
    if task.user_bot_latency_observer:

        @task.user_bot_latency_observer.event_handler("on_latency_measured")
        async def on_latency_measured(observer, latency_seconds):
            message = {
                "type": RealtimeFeedbackType.LATENCY_MEASURED.value,
                "payload": {
                    "latency_seconds": latency_seconds,
                },
            }
            if ws_sender:
                try:
                    ws_message = message
                    if in_memory_logs_buffer.current_node_id:
                        ws_message = {
                            **message,
                            "node_id": in_memory_logs_buffer.current_node_id,
                            "node_name": in_memory_logs_buffer.current_node_name,
                        }
                    await ws_sender(ws_message)
                except Exception as e:
                    logger.debug(f"Failed to send latency via WebSocket: {e}")
            try:
                await in_memory_logs_buffer.append(message)
            except Exception as e:
                logger.error(f"Failed to append latency to logs buffer: {e}")

    # Register turn log handlers for all call types (WebRTC and telephony)
    register_turn_log_handlers(
        transcript_log_coordinator,
        user_context_aggregator,
        assistant_context_aggregator,
    )

    # Register event handlers — resolve provider_id for PostHog tracking
    if not user_provider_id:
        user_obj = await db_client.get_user_by_id(user_id)
        user_provider_id = str(user_obj.provider_id) if user_obj else None
    in_memory_audio_buffer = register_event_handlers(
        task,
        transport,
        workflow_run_id,
        engine=engine,
        audio_buffer=audio_buffer,
        in_memory_logs_buffer=in_memory_logs_buffer,
        transcript_log_coordinator=transcript_log_coordinator,
        pipeline_metrics_aggregator=pipeline_metrics_aggregator,
        audio_config=audio_config,
        pre_call_fetch_task=pre_call_fetch_task,
        user_provider_id=user_provider_id,
        integration_runtime_sessions=integration_runtime_sessions,
        include_transcript_end_timestamps=include_transcript_end_timestamps,
    )

    register_audio_data_handler(audio_buffer, workflow_run_id, in_memory_audio_buffer)

    quantum_announcer = None
    if (
        merged_call_context_vars.get("quantum_internal_session") is True
        and not is_realtime
    ):
        from api.services.pipecat.quantum_result_announcer import (
            QuantumResultAnnouncer,
            register_announcer,
        )

        quantum_announcer = QuantumResultAnnouncer(
            engine,
            merged_call_context_vars["quantum_session_id"],
            task.turn_tracking_observer,
        )
        register_announcer(workflow_run_id, quantum_announcer)

    try:
        # Run the pipeline
        await run_pipeline_worker(task)
        logger.info(f"Task completed for run {workflow_run_id}")
    except asyncio.CancelledError:
        logger.warning("Received CancelledError in _run_pipeline")
    finally:
        if quantum_announcer is not None:
            from api.services.pipecat.quantum_result_announcer import (
                unregister_announcer,
            )

            unregister_announcer(workflow_run_id, quantum_announcer)
        # Close MCP sessions here, not in engine.cleanup(). The anyio cancel
        # scopes opened by MCPClient.start() in engine.initialize() are
        # task-affine; this finally runs in the same task as initialize(),
        # whereas engine.cleanup() runs in a pipecat event-handler task.
        await engine.close_mcp_sessions()
        await feedback_observer.cleanup()
        logger.debug(f"Cleaned up context providers for workflow run {workflow_run_id}")
