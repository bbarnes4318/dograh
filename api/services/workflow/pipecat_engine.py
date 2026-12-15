from typing import TYPE_CHECKING, Awaitable, Callable, Dict, Literal, Optional, Union

from pipecat.adapters.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    CancelFrame,
    EndFrame,
    FunctionCallResultProperties,
    LLMContextFrame,
    TTSSpeakFrame,
)
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.llm_service import FunctionCallParams
from pipecat.services.settings import LLMSettings
from pipecat.utils.enums import EndTaskReason

from api.db import db_client
from api.enums import MuteReason, ToolCategory
from api.schemas.workflow_configurations import ToolFillerConfiguration
from api.services.pipecat.audio_playback import play_audio
from api.services.pipecat.call_hygiene import CallHygieneState
from api.services.pipecat.dtmf import send_dtmf_digits
from api.services.pipecat.output_gate import (
    REASON_TERMINAL_CHAIN,
    ConversationOutputGate,
)
from api.services.pipecat.thinking_cue import ThinkingCue
from api.services.sms.recipient import snapshot_call_parties
from api.services.workflow.turn_guard import WAIT_ANNOUNCEMENT, unsupported_terminal
from api.services.workflow.workflow_graph import Edge, Node, WorkflowGraph

if TYPE_CHECKING:
    from pipecat.frames.frames import Frame
    from pipecat.services.anthropic.llm import AnthropicLLMService
    from pipecat.services.google.llm import GoogleLLMService
    from pipecat.services.openai.llm import OpenAILLMService
    from pipecat.utils.tracing.tracing_context import TracingContext

    LLMService = Union[OpenAILLMService, AnthropicLLMService, GoogleLLMService]

import asyncio
import re

from loguru import logger

# Providers documented to accept OpenAI's `prompt_cache_key`. An
# OpenAI-compatible endpoint that doesn't know the parameter rejects the whole
# request, so this stays an allowlist rather than "anything OpenAI-shaped".
PROMPT_CACHE_KEY_PROVIDERS = frozenset({"openai", "azure"})

# A transition line is meant to be a handful of words. Models sometimes ignore
# that and write a paragraph, which would delay the very generation the line
# exists to cover.
MAX_TRANSITION_MESSAGE_CHARS = 120

# Holding phrases and bare acknowledgments ("got it, one sec", "sorry",
# "one moment") that models put in transition_message. Spoken between real
# sentences they sound like stalling, so they are dropped. Matched against the
# normalized line: lowercase, punctuation (except apostrophes) removed,
# whitespace collapsed.
FILLER_LINE_PATTERN = re.compile(
    r"^((okay|ok|alright|all right|great|perfect|sure|so|um|uh|got it|gotcha"
    r"|sorry|thanks|thank you)\s*)*"
    r"(got it|gotcha|got it thanks|one sec|one second|a sec|a second|just a sec"
    r"|just a second|one moment|just a moment|a moment|give me a sec"
    r"|give me a second|hold on|hang on|bear with me|let me check"
    r"|let me check that|let me see|let me look|let me pull that up|sorry"
    r"|sorry about that|sorry one second|sorry for cutting in|okay|ok|alright"
    r"|sure|thanks|thank you)?$"
)


def _is_filler_line(text: str) -> bool:
    normalized = re.sub(r"[^\w\s']|_", "", text.lower().strip())
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return not normalized or FILLER_LINE_PATTERN.fullmatch(normalized) is not None


def _clean_transition_message(value: object) -> Optional[str]:
    """Normalize a model-supplied transition line, or None if unusable."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if re.fullmatch(WAIT_ANNOUNCEMENT, text, re.I):
        return None
    if not text:
        return None
    if len(text) > MAX_TRANSITION_MESSAGE_CHARS:
        logger.debug(
            f"Transition line over {MAX_TRANSITION_MESSAGE_CHARS} chars, dropping it"
        )
        return None
    if _is_filler_line(text):
        logger.debug(f"Dropping filler transition line: {text!r}")
        return None
    return text


from api.services.managed_model_services import MPS_CORRELATION_ID_CONTEXT_KEY
from api.services.workflow import pipecat_engine_callbacks as engine_callbacks
from api.services.workflow.mcp_tool_session import McpToolSession
from api.services.workflow.pipecat_engine_context_composer import (
    TRANSITION_MESSAGE_ARG,
    compose_functions_for_node,
    compose_system_prompt_for_node,
)
from api.services.workflow.pipecat_engine_context_summarizer import (
    ContextSummarizationManager,
)
from api.services.workflow.pipecat_engine_custom_tools import (
    CustomToolManager,
)
from api.services.workflow.pipecat_engine_variable_extractor import (
    VariableExtractionManager,
)
from api.services.workflow.tools.knowledge_base import (
    retrieve_from_knowledge_base,
)
from api.utils.template_renderer import render_template


class PipecatEngine:
    def __init__(
        self,
        *,
        task: Optional[PipelineWorker] = None,
        llm: Optional["LLMService"] = None,
        inference_llm: Optional["LLMService"] = None,
        context: Optional[LLMContext] = None,
        workflow: WorkflowGraph,
        call_context_vars: dict,
        workflow_run_id: Optional[int] = None,
        node_transition_callback: Optional[
            Callable[[str, str, Optional[str], Optional[str], bool], Awaitable[None]]
        ] = None,
        embeddings_api_key: Optional[str] = None,
        embeddings_model: Optional[str] = None,
        embeddings_base_url: Optional[str] = None,
        embeddings_provider: Optional[str] = None,
        embeddings_endpoint: Optional[str] = None,
        embeddings_api_version: Optional[str] = None,
        has_recordings: bool = False,
        context_compaction_enabled: bool = False,
        tool_filler: Optional["ToolFillerConfiguration"] = None,
        speak_during_transition: bool = False,
        prevent_repeats: bool = False,
        send_dtmf_enabled: bool = False,
        llm_provider: Optional[str] = None,
        prompt_cache_namespace: Optional[str] = None,
        output_gate: Optional[ConversationOutputGate] = None,
    ):
        self.task = task
        # Application-owned switch for AI conversational output. Media
        # playback and terminal tool chains suppress it; a node change resumes
        # it. See api/services/pipecat/output_gate.py.
        self.output_gate = output_gate or ConversationOutputGate()
        self._playback_started = asyncio.Event()
        self._playback_complete = asyncio.Event()
        self._playback_complete.set()
        self.llm = llm
        # LLM used for out-of-band inference (variable extraction, context
        # summarization). Falls back to the pipeline LLM when not provided.
        # In realtime mode the pipeline LLM is a speech-to-speech service
        # that does not implement run_inference, so a separate text LLM
        # must be passed in.
        self.inference_llm = inference_llm or llm
        self.context = context
        self.workflow = workflow
        self._call_context_vars = call_context_vars
        # Who is on this call, captured from call setup before a pre-call
        # fetch can merge external data into _call_context_vars. Send SMS
        # texts the customer from here, never from LLM arguments.
        self._call_parties = snapshot_call_parties(call_context_vars)
        self._workflow_run_id = workflow_run_id
        self._node_transition_callback = node_transition_callback
        self._initialized = False
        self._call_disposed = False
        self._current_node: Optional[Node] = None
        self._gathered_context: dict = {}
        # Machine/screener/answering-bot state shared by the call hygiene
        # guards, the idle handler and the transfer gate.
        self.call_hygiene = CallHygieneState()
        self._user_response_timeout_task: Optional[asyncio.Task] = None
        self._pending_extraction_tasks: set[asyncio.Task] = set()
        # True once a final (synchronous) extraction has run, so the end-of-call
        # and upstream-transfer paths don't redundantly re-extract the same
        # terminal state.
        self._final_extraction_done: bool = False

        # Will be set later in initialize() when we have
        # access to _context
        self._variable_extraction_manager = None

        # Track current LLM reference text for TTS aggregation correction
        self._current_llm_generation_reference_text: str = ""

        # Start-node opening bookkeeping. A caller who speaks before the opening
        # greeting is queued gets a live turn answered by the start prompt, so
        # the static greeting would only make the agent introduce itself twice.
        self._caller_spoke_before_opening: bool = False
        self._opening_queued: bool = False
        self._opening_deferred = False

        # Number of LLM generations started so far. Lets observers tell whether
        # a context append actually led to a generation.
        self._generation_count: int = 0
        self._caller_turn = 0
        self._transition_busy = False
        self._committed_turn = None
        self._last_rejected_turn = None

        # Controls whether user input should be muted
        self._mute_pipeline: bool = False

        # Mute state for queued TTSSpeakFrames (transition speech, custom tool messages)
        # "idle" = not muting, "waiting" = speech queued, "playing" = bot speaking it
        self._queued_speech_mute_state: str = "idle"

        # Tracks whether the bot is currently speaking (for allow_interrupt logic)
        self._bot_is_speaking: bool = False

        # Why should_mute_user() last returned True (see MuteReason), or None.
        self._mute_reason: Optional[str] = None

        # True between the start of a transition tool call and the LLM
        # generation that the transition itself queues.
        self._transition_in_progress: bool = False

        # True once a transfer leg is being originated: from then on the
        # max-duration timer must not hang up the customer and the agent.
        self._transfer_handoff_started: bool = False

        # Custom tool manager (initialized in initialize())
        self._custom_tool_manager: Optional[CustomToolManager] = None

        # Cached organization ID (resolved lazily from workflow run)
        self._organization_id: Optional[int] = None

        # Open MCP tool sessions for this call, keyed by tool_uuid
        self._mcp_sessions: Dict[str, McpToolSession] = {}

        # Embeddings configuration (passed from run_pipeline.py)
        self._embeddings_api_key: Optional[str] = embeddings_api_key
        self._embeddings_model: Optional[str] = embeddings_model
        self._embeddings_base_url: Optional[str] = embeddings_base_url
        self._embeddings_provider: Optional[str] = embeddings_provider
        self._embeddings_endpoint: Optional[str] = embeddings_endpoint
        self._embeddings_api_version: Optional[str] = embeddings_api_version

        # Audio configuration (set via set_audio_config from _run_pipeline)
        self._audio_config = None

        # Transport output processor for injecting audio directly into the
        # output, bypassing STT (set via set_transport_output from _run_pipeline)
        self._transport_output = None

        # Recording audio fetcher (set via set_fetch_recording_audio from _run_pipeline)
        self._fetch_recording_audio = None

        # True when the workflow has active recordings; enables recording
        # response mode instructions on all nodes for in-context learning.
        self._has_recordings: bool = has_recordings

        # Holding phrase spoken when a tool call outruns its deadline.
        self._tool_filler = tool_filler or ToolFillerConfiguration()
        self._last_filler_phrase: Optional[str] = None

        # Let the model supply a line to say while a node transition runs, so
        # the second generation isn't dead air.
        self._speak_during_transition: bool = speak_during_transition

        # Tell the model on every node not to re-ask answered questions or
        # repeat itself (the RepeatGuard enforces it on the spoken output).
        self._prevent_repeats: bool = prevent_repeats

        # Whether the agent can press keys on a phone menu.
        self._send_dtmf_enabled: bool = send_dtmf_enabled

        # Prompt-cache routing (see _apply_prompt_cache_key).
        self._llm_provider: Optional[str] = llm_provider
        self._prompt_cache_namespace: Optional[str] = prompt_cache_namespace

        # Background context summarization on node transitions
        self._context_compaction_enabled: bool = context_compaction_enabled
        self._context_summarization_manager: Optional[ContextSummarizationManager] = (
            None
        )

    async def _get_organization_id(self) -> Optional[int]:
        """Get and cache the organization ID from workflow run."""
        if self._organization_id is None:
            self._organization_id = (
                await db_client.get_organization_id_by_workflow_run_id(
                    self._workflow_run_id
                )
            )
        return self._organization_id

    def _get_otel_context(self):
        """Extract the OTel Context from the task's TracingContext.

        Returns the turn-level context if available, otherwise the
        conversation-level context, or None.
        """
        tracing_ctx: TracingContext | None = getattr(
            self.task, "_tracing_context", None
        )
        if not tracing_ctx:
            return None
        return tracing_ctx.get_turn_context() or tracing_ctx.get_conversation_context()

    async def initialize(self):
        # TODO: May be set_node in a separate task so that we return from initialize immediately
        if self._initialized:
            logger.warning(f"{self.__class__.__name__} already initialized")
            return
        try:
            self._initialized = True

            # Helper that encapsulates variable extraction logic
            self._variable_extraction_manager = VariableExtractionManager(self)

            # Helper that encapsulates custom tool management
            self._custom_tool_manager = CustomToolManager(self)

            # Open persistent MCP server sessions for this call (degrades on failure)
            await self._open_mcp_sessions()

            # Helper that encapsulates context summarization
            if self._context_compaction_enabled:
                self._context_summarization_manager = ContextSummarizationManager(self)

            logger.debug(f"{self.__class__.__name__} initialized")
        except Exception as e:
            logger.error(f"Error initializing {self.__class__.__name__}: {e}")
            raise

    async def _update_llm_context(self, system_prompt: str, functions: list[dict]):
        """Update LLM settings with the composed system prompt and tool list."""

        if functions:
            tools_schema = ToolsSchema(standard_tools=functions)
            self.context.set_tools(tools_schema)

        # For Gemini Live, set context on the LLM before _update_settings so that
        # _connect (triggered by reconnect) can read tools from it.
        if hasattr(self.llm, "_context") and not self.llm._context and self.context:
            self.llm._context = self.context

        await self.llm._update_settings(LLMSettings(system_instruction=system_prompt))

    def _apply_prompt_cache_key(self, node_id: str) -> None:
        """Point the provider at a per-node prompt cache.

        Every turn inside a node resends the same system prompt and tool
        schemas, and so does every *other call* running the same workflow
        version — a campaign dialling thousands of leads reuses one prefix.
        Providers cache on that prefix automatically, but a cache key makes
        requests that share it land on the same cache instead of scattering.

        Only set for providers documented to accept it; an OpenAI-compatible
        endpoint that doesn't know the parameter would reject the request.
        """
        if self._prompt_cache_namespace is None:
            return
        if self._llm_provider not in PROMPT_CACHE_KEY_PROVIDERS:
            return
        settings = getattr(self.llm, "_settings", None)
        extra = getattr(settings, "extra", None)
        if not isinstance(extra, dict):
            return
        extra["prompt_cache_key"] = f"{self._prompt_cache_namespace}:{node_id}"

    def _format_prompt(self, prompt: str) -> str:
        """Delegate prompt formatting to the shared workflow.utils implementation."""

        return render_template(prompt, self._call_context_vars)

    def _turn_key(self):
        return getattr(self, "_caller_turn", 0), getattr(self, "_generation_count", 0)

    def _retry_rejected_terminal(self):
        # A model that repeats the same invalid selection must not spin.
        retry = getattr(self, "_last_rejected_turn", None) != self._caller_turn
        self._last_rejected_turn = self._caller_turn
        return retry

    def _can_transition(self, turn):
        return (
            not self._call_disposed
            and not self._transition_busy
            and self._committed_turn != (self._current_node.id, turn)
        )

    def _still_current(self, source, turn):
        return (
            not self._call_disposed
            and self._current_node is source
            and self._turn_key() == turn
        )

    async def _create_transition_func(
        self,
        name: str,
        transition_to_node: str,
        transition_speech: Optional[str] = None,
        transition_speech_type: Optional[str] = None,
        transition_speech_recording_id: Optional[str] = None,
        edge: Optional[Edge] = None,
    ):
        async def transition_func(function_call_params: FunctionCallParams) -> None:
            """Inner function that handles the node change tool calls"""
            source = self._current_node
            turn = self._turn_key()
            target = self.workflow.nodes[transition_to_node] if edge else None
            wait = False
            fixed_queued = False
            mode = "auto"

            async def reject(reason: str, retry: bool = False):
                logger.info(
                    f"transition rejected run={self._workflow_run_id} turn={turn} reason={reason} tool={name}"
                )
                await function_call_params.result_callback(
                    {"status": "ignored", "reason": reason},
                    properties=FunctionCallResultProperties(run_llm=retry),
                )

            if edge:
                logger.info(
                    f"transition run={self._workflow_run_id} turn={turn} "
                    f"edge={edge.id} source={edge.source} target={edge.target} "
                    f"candidates={[e.id for e in source.out_edges]}"
                )
                if source.id != edge.source or not self._can_transition(turn):
                    return await reject("stale_or_competing")
                route = (
                    f"{edge.label} {target.id} {target.name} {transition_speech or ''}"
                )
                if target.is_end and unsupported_terminal(self.context.messages, route):
                    return await reject(
                        "continue_conversation", retry=self._retry_rejected_terminal()
                    )
                mode = edge.data.transition_response
                wait = not target.is_end and (
                    mode == "wait"
                    or (
                        mode == "auto"
                        and transition_speech_type != "audio"
                        and (transition_speech or "").rstrip().endswith(("?", "？"))
                    )
                )

            interruptible = wait and getattr(target, "allow_interrupt", False)
            self._transition_busy = True
            # Held until the generation this transition queues actually starts,
            # so anything else adding to the context meanwhile (e.g. replayed
            # muted speech) rides that generation instead of racing it.
            self._transition_in_progress = True

            try:
                # Perform variable extraction before transitioning to new node
                await self._perform_variable_extraction_if_needed(self._current_node)

                if edge and not self._still_current(source, turn):
                    self._transition_in_progress = False
                    return await reject("superseded")

                if (
                    edge
                    and target.is_end
                    and unsupported_terminal(self.context.messages, route)
                ):
                    self._transition_in_progress = False
                    return await reject(
                        "continue_conversation", retry=self._retry_rejected_terminal()
                    )

                # Queue transition speech/audio before switching nodes
                speech_type = transition_speech_type or "text"
                if (
                    speech_type == "audio"
                    and transition_speech_recording_id
                    and self._fetch_recording_audio
                ):
                    logger.info(
                        f"Playing transition audio: {transition_speech_recording_id}"
                    )
                    result = await self._fetch_recording_audio(
                        recording_pk=int(transition_speech_recording_id)
                    )
                    if edge and not self._still_current(source, turn):
                        self._transition_in_progress = False
                        return await reject("superseded")
                    if result:
                        fixed_queued = True
                        self._queued_speech_mute_state = (
                            "idle" if interruptible else "waiting"
                        )
                        await play_audio(
                            result.audio,
                            sample_rate=self._audio_config.pipeline_sample_rate
                            if self._audio_config
                            else 16000,
                            queue_frame=self._transport_output.queue_frame,
                            transcript=result.transcript,
                            persist_to_logs=True,
                        )
                    else:
                        logger.warning(
                            f"Failed to fetch transition audio {transition_speech_recording_id}"
                        )
                elif transition_speech:
                    fixed_queued = True
                    logger.info(f"Queueing fixed speech turn={turn}")
                    self._queued_speech_mute_state = (
                        "idle" if interruptible else "waiting"
                    )
                    await self.task.queue_frame(
                        TTSSpeakFrame(
                            transition_speech,
                            append_to_context=wait,
                            persist_to_logs=True,
                        )
                    )
                else:
                    # No configured line for this edge — use the one the model
                    # supplied in this very tool call, so the second generation
                    # (the one that speaks in the new node) isn't dead air.
                    model_message = _clean_transition_message(
                        (function_call_params.arguments or {}).get(
                            TRANSITION_MESSAGE_ARG
                        )
                    )
                    if model_message:
                        logger.info(f"Queueing model transition line turn={turn}")
                        self._queued_speech_mute_state = (
                            "idle" if interruptible else "waiting"
                        )
                        await self.task.queue_frame(
                            TTSSpeakFrame(
                                model_message,
                                append_to_context=True,
                                persist_to_logs=True,
                            )
                        )

                # Set context for the new node, so that when the function call result
                # frame is received by LLMContextAggregator and an LLM generation
                # is done, we have updated context and functions
                if edge and not self._still_current(source, turn):
                    self._transition_in_progress = False
                    return await reject("superseded")
                await self.set_node(transition_to_node)
                self._committed_turn = (getattr(source, "id", None), turn)
                logger.info(
                    f"transition committed run={getattr(self, '_workflow_run_id', None)} turn={turn} target={transition_to_node} wait={wait}"
                )
                destination = self._current_node
                if wait:
                    self._transition_in_progress = False

                async def on_context_updated() -> None:
                    """
                    pipecat framework will run this function after the function call result has been updated in the context.
                    This way, when we do set_node from within this function, and go for LLM completion with updated
                    system prompts, the context is updated with function call result.
                    """
                    if destination.is_end and self._current_node is destination:
                        self._transition_in_progress = False
                        await self.end_call_with_reason(
                            EndTaskReason.USER_QUALIFIED.value
                        )

                result = {"status": "done"}

                properties = FunctionCallResultProperties(
                    run_llm=False
                    if wait
                    or (destination.is_end and fixed_queued and mode != "generate")
                    else None,
                    on_context_updated=on_context_updated,
                )

                # Call results callback from the pipecat framework
                # so that a new llm generation can be triggred if
                # required
                await function_call_params.result_callback(
                    result, properties=properties
                )

            except asyncio.CancelledError:
                self._transition_in_progress = False
                raise
            except Exception as e:
                self._transition_in_progress = False
                logger.error(f"Error in transition function {name}: {str(e)}")
                error_result = {"status": "error", "error": str(e)}
                await function_call_params.result_callback(error_result)

            finally:
                self._transition_busy = False

        return transition_func

    async def _register_transition_function_with_llm(
        self,
        name: str,
        transition_to_node: str,
        transition_speech: Optional[str] = None,
        transition_speech_type: Optional[str] = None,
        transition_speech_recording_id: Optional[str] = None,
        edge: Optional[Edge] = None,
    ):
        logger.debug(
            f"Registering function {name} to transition to node {transition_to_node} with LLM"
        )

        # Create transition function
        transition_func = await self._create_transition_func(
            name,
            transition_to_node,
            transition_speech,
            transition_speech_type,
            transition_speech_recording_id,
            edge,
        )

        # Register function with LLM
        self.llm.register_function(
            name,
            transition_func,
            is_node_transition=True,
        )

    async def _register_send_dtmf_function(self) -> None:
        """Let the agent press keys on a phone menu.

        Queued on the transport output so the tones go out on the media stream
        the provider's serializer is already encoding.
        """

        async def send_dtmf_func(function_call_params: FunctionCallParams) -> None:
            digits = (function_call_params.arguments or {}).get("digits", "")
            queue_frame = (
                self._transport_output.queue_frame
                if self._transport_output is not None
                else None
            )
            result = await send_dtmf_digits(queue_frame, digits)
            await function_call_params.result_callback(result)

        self.llm.register_function("send_dtmf", send_dtmf_func)

    async def _register_knowledge_base_function(
        self, document_uuids: list[str]
    ) -> None:
        """Register knowledge base retrieval function with the LLM.

        Args:
            document_uuids: List of document UUIDs to filter the search by
        """
        logger.debug(
            f"Registering knowledge base retrieval function with {len(document_uuids)} document(s)"
        )

        async def retrieve_kb_func(function_call_params: FunctionCallParams) -> None:
            logger.info("LLM Function Call EXECUTED: retrieve_from_knowledge_base")
            logger.info(f"Arguments: {function_call_params.arguments}")

            try:
                query = function_call_params.arguments.get("query", "")
                organization_id = await self._get_organization_id()

                if not organization_id:
                    raise ValueError(
                        "Organization ID not available for knowledge base retrieval"
                    )

                result = await retrieve_from_knowledge_base(
                    query=query,
                    organization_id=organization_id,
                    document_uuids=document_uuids,
                    limit=3,  # Return top 3 most relevant chunks
                    embeddings_api_key=self._embeddings_api_key,
                    embeddings_model=self._embeddings_model,
                    embeddings_base_url=self._embeddings_base_url,
                    embeddings_provider=self._embeddings_provider,
                    embeddings_endpoint=self._embeddings_endpoint,
                    embeddings_api_version=self._embeddings_api_version,
                    correlation_id=self._call_context_vars.get(
                        MPS_CORRELATION_ID_CONTEXT_KEY
                    ),
                    tracing_context=self._get_otel_context(),
                )

                await function_call_params.result_callback(result)

            except Exception as e:
                logger.error(f"Knowledge base retrieval failed: {e}")
                await function_call_params.result_callback(
                    {"error": str(e), "chunks": [], "query": query, "total_results": 0}
                )

        # Register the function with the LLM
        self.llm.register_function("retrieve_from_knowledge_base", retrieve_kb_func)

    async def _perform_variable_extraction_if_needed(
        self, node: Optional[Node], run_in_background: bool = True
    ) -> None:
        """Perform variable extraction if the node has extraction enabled.

        Args:
            node: The node to extract variables from.
            run_in_background: If True, runs extraction as a fire-and-forget task.
                If False, awaits the extraction synchronously.
        """
        if not (node and node.extraction_enabled and node.extraction_variables):
            return

        # Capture the current turn context for otel tracing
        # before creating the background task.
        parent_context = self._get_otel_context()

        extraction_prompt = self._format_prompt(node.extraction_prompt)
        extraction_variables = [
            v.model_copy(update={"prompt": self._format_prompt(v.prompt)})
            if v.prompt
            else v
            for v in node.extraction_variables
        ]

        async def _do_extraction():
            try:
                logger.debug(f"Starting variable extraction for node: {node.name}")
                extracted_data = (
                    await self._variable_extraction_manager._perform_extraction(
                        extraction_variables, parent_context, extraction_prompt
                    )
                )
                if not isinstance(extracted_data, dict):
                    logger.warning(
                        f"Variable extraction for node {node.name} returned "
                        f"{type(extracted_data).__name__} instead of dict, "
                        f"skipping update. Data: {extracted_data}"
                    )
                    return
                self._gathered_context.update(extracted_data)
                extracted_variables = self._gathered_context.setdefault(
                    "extracted_variables", {}
                )
                extracted_variables.update(extracted_data)
                logger.debug(
                    f"Variable extraction completed for node: {node.name}. Extracted: {extracted_data}"
                )
            except Exception as e:
                logger.error(
                    f"Error during variable extraction for node {node.name}: {str(e)}"
                )

        if run_in_background:
            logger.debug(
                f"Scheduling background variable extraction for node: {node.name}"
            )
            task = asyncio.create_task(
                _do_extraction(), name=f"variable-extraction:{node.name}"
            )
            self._pending_extraction_tasks.add(task)
            task.add_done_callback(self._pending_extraction_tasks.discard)
        else:
            logger.debug(
                f"Performing synchronous variable extraction for node: {node.name}"
            )
            await _do_extraction()

    async def _await_pending_extractions(self, timeout: float = 30.0) -> None:
        """Await all in-flight background extraction tasks.

        Args:
            timeout: Maximum seconds to wait for pending extractions.
        """
        if not self._pending_extraction_tasks:
            return

        task_names = [t.get_name() for t in self._pending_extraction_tasks]
        logger.debug(
            f"Awaiting {len(self._pending_extraction_tasks)} pending extraction task(s): {task_names}"
        )
        start_time = asyncio.get_event_loop().time()
        try:
            results = await asyncio.wait_for(
                asyncio.gather(*self._pending_extraction_tasks, return_exceptions=True),
                timeout=timeout,
            )
            elapsed = asyncio.get_event_loop().time() - start_time
            # Log any exceptions returned by gather
            for task_name, result in zip(task_names, results):
                if isinstance(result, Exception):
                    logger.error(
                        f"Pending extraction task '{task_name}' failed: {result}"
                    )
            logger.debug(f"All pending extraction tasks completed in {elapsed:.2f}s")
        except asyncio.TimeoutError:
            incomplete = [
                t.get_name() for t in self._pending_extraction_tasks if not t.done()
            ]
            logger.warning(
                f"Timed out waiting for pending extraction tasks after {timeout}s. "
                f"Incomplete: {incomplete}"
            )

    async def perform_final_variable_extraction(self) -> None:
        """Flush in-flight + current-node variable extraction synchronously.

        Awaits any background extractions still running from previous nodes,
        then runs the current node's extraction inline so callers that need the
        freshest extracted variables before acting can rely on them -- e.g.
        end_call_with_reason before disposing the call, or an external-PBX
        transfer that maps extracted variables into a provider lead update
        call before handing the customer off.

        Idempotent: only the first call does work. The external-PBX transfer
        runs this just before forwarding update_lead, so the subsequent
        end_call_with_reason would otherwise re-extract the same terminal state.
        """
        if self._final_extraction_done:
            logger.debug("Final variable extraction already performed; skipping")
            return
        self._final_extraction_done = True
        await self._await_pending_extractions()
        await self._perform_variable_extraction_if_needed(
            self._current_node, run_in_background=False
        )

    async def _setup_llm_context(self, node: Node) -> None:
        """Common method to set up LLM context"""
        # Set OTel span name for tracing
        try:
            self.context.set_otel_span_name(f"llm-{node.name}")
        except AttributeError:
            logger.warning("context has no set_otel_span_name method")

        # Register transition functions if not an end node
        if not node.is_end:
            for outgoing_edge in node.out_edges:
                await self._register_transition_function_with_llm(
                    outgoing_edge.get_function_name(),
                    outgoing_edge.target,
                    outgoing_edge.transition_speech,
                    outgoing_edge.data.transition_speech_type,
                    outgoing_edge.data.transition_speech_recording_id,
                    outgoing_edge,
                )

        # Register custom tool handlers for this node
        if self._custom_tool_manager and (
            node.tool_uuids
            or (self._custom_tool_manager.quantum_internal is True and not node.is_end)
        ):
            await self._custom_tool_manager.register_handlers(
                node.tool_uuids,
                mcp_tool_filters=getattr(node, "mcp_tool_filters", None),
            )

        # Register knowledge base retrieval handler if node has documents
        if node.document_uuids:
            await self._register_knowledge_base_function(node.document_uuids)

        # Compose prompt and functions via the context composer module
        system_prompt = compose_system_prompt_for_node(
            node=node,
            workflow=self.workflow,
            format_prompt=self._format_prompt,
            has_recordings=self._has_recordings,
            include_no_repeat_rules=self._prevent_repeats,
        )
        if self._send_dtmf_enabled:
            await self._register_send_dtmf_function()

        functions = await compose_functions_for_node(
            node=node,
            custom_tool_manager=self._custom_tool_manager,
            include_transition_message=self._speak_during_transition,
            include_send_dtmf=self._send_dtmf_enabled,
        )
        self._apply_prompt_cache_key(node.id)
        await self._update_llm_context(system_prompt, functions)

    @property
    def current_node_name(self) -> Optional[str]:
        """Name of the workflow node the call is on, if any."""
        return self._current_node.name if self._current_node else None

    async def set_node(self, node_id: str, emit_transition_event: bool = True):
        """
        Simplified set_node implementation according to v2 PRD.
        """
        node = self.workflow.nodes[node_id]

        logger.debug(
            f"Executing node: name: {node.name} allow_interrupt: {node.allow_interrupt} is_end: {node.is_end}"
        )

        # Track previous node for transition event
        previous_node_name = self._current_node.name if self._current_node else None
        previous_node_id = self._current_node.id if self._current_node else None

        # Set current node for all nodes (including static ones) so STT mute filter works
        self._current_node = node

        # Moving to another node is an explicit workflow decision: any terminal
        # tool chain is over and conversational output may resume.
        if previous_node_id is not None and previous_node_id != node_id:
            self.resume_conversation_output()

        # Track visited nodes in gathered context for call tags
        nodes_visited = self._gathered_context.setdefault("nodes_visited", [])
        if node.name not in nodes_visited:
            nodes_visited.append(node.name)

        # Send node transition event if callback is provided
        if emit_transition_event and self._node_transition_callback:
            try:
                await self._node_transition_callback(
                    node_id,
                    node.name,
                    previous_node_id,
                    previous_node_name,
                    node.allow_interrupt,
                )
            except Exception as e:
                # Log but don't fail - feedback is non-critical
                logger.debug(f"Failed to send node transition event: {e}")

        # Handle start nodes
        if node.is_start:
            await self._handle_start_node(node)
        # Handle end nodes
        elif node.is_end:
            await self._handle_end_node(node)
        # Handle normal agent nodes
        else:
            await self._handle_agent_node(node)

        # Summarize context in background after non-start node transitions
        # to clean up tool calls from previous nodes
        if previous_node_id is not None and self._context_summarization_manager:
            self._context_summarization_manager.start()

    async def _handle_start_node(self, node: Node) -> None:
        """Handle start node execution."""
        # A caller may speak during a configured delay. Install tools and
        # instructions before allowing that turn to generate a response.
        await self._setup_llm_context(node)
        # Check if delayed start is enabled
        if node.delayed_start:
            # Honor the configured delay after installing the start context.
            delay_duration = node.delayed_start_duration or 2.0
            logger.debug(
                f"Delayed start enabled - waiting {delay_duration} seconds before speaking"
            )
            await asyncio.sleep(delay_duration)

    def get_node_greeting(self, node_id: str) -> Optional[tuple[str, Optional[str]]]:
        """Return the greeting info for a node, or None if not configured.

        Returns:
            A tuple of (greeting_type, value) where:
            - ("text", rendered_text) for text greetings spoken via TTS
            - ("audio", recording_id) for pre-recorded audio greetings
            Or None if no greeting is configured.
        """
        node = self.workflow.nodes.get(node_id)
        if not node:
            return None

        greeting_type = node.greeting_type or "text"

        if greeting_type == "audio" and node.greeting_recording_id:
            return ("audio", node.greeting_recording_id)

        if node.greeting:
            return ("text", self._format_prompt(node.greeting))

        return None

    def get_start_greeting(self) -> Optional[tuple[str, Optional[str]]]:
        """Return the greeting info for the start node, or None if not configured."""
        return self.get_node_greeting(self.workflow.start_node_id)

    async def queue_node_opening(
        self,
        *,
        node_id: str,
        previous_node_id: Optional[str] = None,
        generate_if_no_greeting: bool = False,
    ) -> Literal["none", "greeting", "llm"]:
        """Queue the opening behavior for a node.

        This is the shared source of truth for how a node begins once the
        engine is ready and the node has already been set on the context.

        Returns:
            "greeting" when a text/audio greeting was queued,
            "llm" when an initial LLM generation was queued,
            "none" when nothing was queued.
        """
        is_start_opening = (
            previous_node_id is None and node_id == self.workflow.start_node_id
        )
        if is_start_opening and (self._opening_queued or self._call_disposed):
            return "none"
        if is_start_opening and self._caller_spoke_before_opening:
            logger.info("Caller spoke before greeting; letting the live turn answer")
            self._opening_deferred = True
            return "none"

        result = await self._queue_node_opening(
            node_id=node_id,
            previous_node_id=previous_node_id,
            generate_if_no_greeting=generate_if_no_greeting,
        )
        if is_start_opening and result != "none":
            self._opening_queued = True
        return result

    async def _queue_node_opening(
        self,
        *,
        node_id: str,
        previous_node_id: Optional[str],
        generate_if_no_greeting: bool,
    ) -> Literal["none", "greeting", "llm"]:
        if previous_node_id != node_id:
            greeting_info = self.get_node_greeting(node_id)
            if greeting_info:
                greeting_type, greeting_value = greeting_info
                if (
                    greeting_type == "audio"
                    and greeting_value
                    and self._fetch_recording_audio
                    and self._transport_output is not None
                ):
                    logger.debug(f"Playing audio greeting recording: {greeting_value}")
                    result = await self._fetch_recording_audio(
                        recording_pk=int(greeting_value)
                    )
                    if result:
                        await play_audio(
                            result.audio,
                            sample_rate=self._audio_config.pipeline_sample_rate
                            if self._audio_config
                            else 16000,
                            queue_frame=self._transport_output.queue_frame,
                            transcript=result.transcript,
                            append_to_context=True,
                        )
                        return "greeting"
                    logger.warning(
                        f"Failed to fetch audio greeting {greeting_value}, "
                        "falling back to LLM generation"
                    )
                elif greeting_value and self.task is not None:
                    logger.debug("Playing text greeting via TTS")
                    # append_to_context=True so the assistant aggregator commits
                    # the greeting to the LLM context once TTS finishes; without
                    # it the LLM would re-greet on its first generation.
                    await self.task.queue_frame(
                        TTSSpeakFrame(greeting_value, append_to_context=True)
                    )
                    return "greeting"

        if (
            generate_if_no_greeting
            and self.llm is not None
            and self.context is not None
        ):
            logger.debug("Queueing initial LLM generation for node opening")
            # Queue after the voicemail detector in the live pipeline so the
            # detector can gate initial generations when needed.
            await self.llm.queue_frame(LLMContextFrame(self.context))
            return "llm"

        return "none"

    async def _handle_end_node(self, node: Node) -> None:
        """Handle end node execution."""
        # Setup LLM context with prompts and functions.
        await self._setup_llm_context(node)

    async def _handle_agent_node(self, node: Node) -> None:
        """Handle agent node execution."""
        # Setup LLM context with prompts and functions.
        await self._setup_llm_context(node)

    async def end_call_with_reason(
        self,
        reason: str,
        abort_immediately: bool = False,
    ):
        """
        Centralized method to end the call with disposition mapping
        """
        if self._call_disposed:
            logger.debug(f"Call already Disposed: {self._call_disposed}")
            return

        self._call_disposed = True
        logger.info(
            f"terminal run={self._workflow_run_id} turn={self._turn_key()} reason={reason} abort={abort_immediately}"
        )

        # Mute the pipeline
        self._mute_pipeline = True

        if reason not in (
            EndTaskReason.PIPELINE_ERROR.value,
            EndTaskReason.VOICEMAIL_DETECTED.value,
        ):
            # Flush in-flight + current-node extractions synchronously before ending
            await self.perform_final_variable_extraction()

        frame_to_push = (
            CancelFrame(reason=reason) if abort_immediately else EndFrame(reason=reason)
        )

        # Record the call disposition: prefer one extracted from the conversation,
        # otherwise fall back to the disconnect reason.
        call_disposition = self._gathered_context.get("call_disposition", "") or reason
        self._gathered_context["call_disposition"] = call_disposition
        self._gathered_context["mapped_call_disposition"] = call_disposition

        if call_disposition:
            call_tags = self._gathered_context.get("call_tags", [])
            if call_disposition not in call_tags:
                call_tags.append(call_disposition)
            self._gathered_context["call_tags"] = call_tags

        # Hangup strategies run while serializing the terminal frame. Persist
        # the final extracted values first so external-PBX adapters can apply
        # workflow lead-field mappings before terminating the customer leg.
        try:
            await db_client.update_workflow_run(
                run_id=self._workflow_run_id,
                gathered_context=self._gathered_context,
            )
        except Exception as exc:
            # Call teardown must never be held hostage by an enrichment write.
            logger.warning(
                f"Could not persist final gathered context before hangup: {exc}"
            )

        logger.debug(
            f"Finishing run with reason: {reason}, disposition: {call_disposition} "
            f"queueing frame {frame_to_push}"
        )
        await self.task.queue_frame(frame_to_push)

    async def end_call_for_hygiene(
        self, *, disposition: str, tag: str, abort_immediately: bool
    ):
        """End a call the call hygiene guards decided nobody is on.

        Sets the disposition up front so it wins over the disconnect reason,
        and tags which guard fired. Machine ends skip final extraction — there
        is no conversation to extract from.
        """
        if self._call_disposed:
            return

        self._gathered_context["call_disposition"] = disposition
        call_tags = self._gathered_context.get("call_tags", [])
        if tag not in call_tags:
            call_tags.append(tag)
        self._gathered_context["call_tags"] = call_tags

        if disposition == "no_speech":
            reason = EndTaskReason.USER_IDLE_MAX_DURATION_EXCEEDED.value
        else:
            reason = EndTaskReason.VOICEMAIL_DETECTED.value

        logger.info(
            f"Call hygiene ending call: disposition={disposition} tag={tag} "
            f"abort_immediately={abort_immediately}"
        )
        await self.end_call_with_reason(reason, abort_immediately=abort_immediately)

    # ------------------------------------------------------------------
    # Conversation output gate / deterministic playback
    # ------------------------------------------------------------------

    @property
    def conversation_output_enabled(self) -> bool:
        return self.output_gate.enabled

    def suppress_conversation_output(self, reason: str = REASON_TERMINAL_CHAIN) -> None:
        """Stop the voice model/TTS from speaking until a node resumes it."""
        self.output_gate.suppress(reason)

    def resume_conversation_output(self) -> None:
        self.output_gate.resume()

    def begin_playback_wait(self) -> None:
        """Arm playback-complete tracking; call right before queueing audio."""
        self._playback_started.clear()
        self._playback_complete.clear()

    async def wait_for_playback_complete(self, timeout: float) -> bool:
        """Wait until the bot finishes the audio queued after ``begin_playback_wait``.

        Returns False on timeout (playback state is then released so the
        chain can still proceed deterministically).
        """
        try:
            await asyncio.wait_for(self._playback_complete.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            logger.warning(f"Playback did not signal completion within {timeout:.1f}s")
            self._playback_complete.set()
            return False

    def playback_transition_edge(self) -> Optional[Edge]:
        """The current node's edge flagged ``transition_on_playback_complete``.

        None for every node without that flag, which keeps Play Audio on its
        default behavior there.
        """
        node = self._current_node
        if node is None or node.is_end:
            return None
        for edge in node.out_edges:
            if edge.transition_on_playback_complete:
                return edge
        return None

    async def transition_after_playback(
        self, edge: Edge, function_call_params: FunctionCallParams
    ) -> None:
        """Take ``edge`` once its source node's audio has finished playing.

        Same steps as an LLM-chosen transition (extraction, ``set_node``, end
        node handling), but driven by playback completion. The tool result is
        delivered with an immediate generation unless the edge requests a wait.
        """
        source = self._current_node
        turn = self._turn_key()

        async def ignore(reason="superseded", retry=False):
            self.resume_conversation_output()
            await function_call_params.result_callback(
                {"status": "ignored", "reason": reason},
                properties=FunctionCallResultProperties(run_llm=retry),
            )

        if source.id != edge.source or not self._can_transition(turn):
            return await ignore()
        target = self.workflow.nodes[edge.target]
        route = f"{edge.label} {target.id} {target.name}"
        if target.is_end and unsupported_terminal(self.context.messages, route):
            return await ignore(
                "continue_conversation", self._retry_rejected_terminal()
            )
        self._transition_busy = True
        self._transition_in_progress = True
        try:
            await self._perform_variable_extraction_if_needed(source)
            if not self._still_current(source, turn):
                self._transition_in_progress = False
                return await ignore()
            if target.is_end and unsupported_terminal(self.context.messages, route):
                self._transition_in_progress = False
                return await ignore(
                    "continue_conversation", self._retry_rejected_terminal()
                )
            await self.set_node(edge.target)
            self._committed_turn = (getattr(source, "id", None), turn)
            destination = self._current_node
            wait = edge.data.transition_response == "wait" and not destination.is_end
            if wait:
                self._transition_in_progress = False

            async def on_context_updated() -> None:
                if destination.is_end and self._current_node is destination:
                    self._transition_in_progress = False
                    await self.end_call_with_reason(EndTaskReason.USER_QUALIFIED.value)

            await function_call_params.result_callback(
                {"status": "success", "action": "playback_complete"},
                properties=FunctionCallResultProperties(
                    run_llm=not wait, on_context_updated=on_context_updated
                ),
            )
        except (Exception, asyncio.CancelledError):
            self._transition_in_progress = False
            self.resume_conversation_output()
            raise
        finally:
            self._transition_busy = False

    async def should_mute_user(self, frame: "Frame") -> bool:
        """
        Callback for CallbackUserMuteStrategy to determine if the user should be muted.

        This method tracks bot speaking state from frames and mutes the user when:
        - The pipeline is being shut down (_mute_pipeline is True), OR
        - Queued speech (transition/tool message) is pending or playing, OR
        - The bot is speaking AND the current node has allow_interrupt=False

        Side effect: records *why* the user is muted on ``_mute_reason`` so the
        muted-speech buffer can tell "the caller talked over a no-interrupt
        node" (worth replaying) apart from "the call is tearing down" (not).

        Returns:
            True if the user should be muted, False otherwise.
        """
        # Track bot speaking state from frames
        if isinstance(frame, BotStartedSpeakingFrame):
            self._bot_is_speaking = True
            if self._queued_speech_mute_state == "waiting":
                self._queued_speech_mute_state = "playing"
            if not self._playback_complete.is_set():
                self._playback_started.set()
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self._bot_is_speaking = False
            self._queued_speech_mute_state = "idle"
            if not self._playback_complete.is_set() and self._playback_started.is_set():
                self._playback_complete.set()

        # Always mute if pipeline is shutting down
        if self._mute_pipeline:
            self._mute_reason = MuteReason.SHUTDOWN
            return True

        # Mute while queued speech (transition/tool message) is pending or playing
        if self._queued_speech_mute_state != "idle":
            self._mute_reason = MuteReason.QUEUED_SPEECH
            return True

        # Mute if bot is speaking and current node doesn't allow interruption
        if self._bot_is_speaking and self._current_node:
            # If we should not allow interruption, mute the pipeline
            if not self._current_node.allow_interrupt:
                self._mute_reason = MuteReason.NO_INTERRUPT
                return True

        self._mute_reason = None
        return False

    def get_mute_reason(self) -> Optional[str]:
        """Return why ``should_mute_user`` last asked for the user to be muted.

        ``None`` means the engine is not currently asking for a mute. Note that
        the user aggregator can still be muted by another strategy (e.g. while a
        function call runs), which this does not describe.
        """
        return self._mute_reason

    def thinking_cue(self, *, enabled: bool = True) -> ThinkingCue:
        """Build a cue that fills the silence if the wrapped call runs long.

        Remembers the phrase it spoke so back-to-back tool calls don't repeat
        the same line. Pass ``enabled=False`` for a call site that has already
        said something on its own.
        """

        def _remember(phrase: str) -> None:
            self._last_filler_phrase = phrase

        return ThinkingCue(
            queue_frame=self.task.queue_frame if self.task is not None else None,
            phrases=self._tool_filler.phrases,
            delay_seconds=self._tool_filler.delay_seconds,
            enabled=enabled and self._tool_filler.enabled,
            last_phrase=self._last_filler_phrase,
            on_spoken=_remember,
        )

    async def resolve_opening_turn(self, content):
        """Undo suppression when a VAD start produced no caller utterance."""
        if (
            self._opening_queued
            or self._call_disposed
            or not self._caller_spoke_before_opening
        ):
            return
        if (content or "").strip() or self._generation_count:
            self._opening_queued = True
            return
        self._caller_spoke_before_opening = False
        if (
            self._opening_deferred
            and self._current_node is self.workflow.nodes[self.workflow.start_node_id]
        ):
            self._opening_deferred = False
            await self.queue_node_opening(
                node_id=self.workflow.start_node_id, generate_if_no_greeting=True
            )

    def mark_caller_turn_started(self) -> None:
        """Record that the caller began a turn.

        Only matters until the start-node opening has been queued; a turn that
        starts after the greeting is queued is an ordinary interruption.
        """
        self._caller_turn = getattr(self, "_caller_turn", 0) + 1
        if not self._opening_queued:
            self._caller_spoke_before_opening = True

    def get_generation_count(self) -> int:
        """Number of LLM generations started so far in this call."""
        return self._generation_count

    def is_transition_in_progress(self) -> bool:
        """True while a node transition is mid-flight.

        The transition itself queues an LLM generation once the function-call
        result lands in the context, so anything else that wants to add a user
        message during this window should append it without asking for a second
        generation.
        """
        return self._transition_in_progress

    def create_user_idle_handler(
        self, idle_behavior=None, base_timeout=None, call_hygiene=None
    ):
        """
        Returns a UserIdleHandler that manages user-idle timeouts with state.
        The handler walks the configured nudge ladder, escalating from a fast
        canned prompt to ending the call.

        Args:
            idle_behavior: Optional IdleBehaviorConfiguration. Falls back to
                the built-in ladder when not supplied.
            base_timeout: The aggregator's configured idle timeout
                (``max_user_idle_timeout``), so the handler can restore it
                after a nudge has pushed its own longer one.
            call_hygiene: Optional CallHygieneConfiguration. Enables the
                short first-response ladder for callers who never speak.
        """
        if idle_behavior is None:
            return engine_callbacks.create_user_idle_handler(
                self, base_timeout=base_timeout, call_hygiene=call_hygiene
            )
        return engine_callbacks.create_user_idle_handler(
            self,
            nudges=idle_behavior.nudges,
            enabled=idle_behavior.enabled,
            base_timeout=base_timeout,
            call_hygiene=call_hygiene,
        )

    def create_max_duration_callback(self):
        """
        This callback is called when the call duration exceeds the max duration.
        We use this to send the EndTaskFrame.
        """
        return engine_callbacks.create_max_duration_callback(self)

    def create_generation_started_callback(self):
        """
        This callback is called when a new generation starts.
        This is used to reset the flags that control the flow of the engine.
        """
        return engine_callbacks.create_generation_started_callback(self)

    def create_aggregation_correction_callback(self) -> Callable[[str], str]:
        """Create a callback that corrects corrupted aggregation using reference text."""
        return engine_callbacks.create_aggregation_correction_callback(self)

    def set_context(self, context: LLMContext) -> None:
        """Set the LLM context.

        This allows setting the context after the engine has been created,
        which is useful when the context needs to be created after the engine.
        """
        self.context = context

    def set_task(self, task: PipelineWorker) -> None:
        """Set the pipeline task.

        This allows setting the task after the engine has been created,
        which is useful when the task needs to be created after the engine.
        """
        self.task = task

    def set_audio_config(self, audio_config) -> None:
        """Set the audio configuration for the pipeline."""
        self._audio_config = audio_config

    def set_transport_output(self, transport_output) -> None:
        """Set the transport output processor for direct audio playback.

        Audio queued here bypasses STT and the rest of the pipeline,
        going straight to the caller.
        """
        self._transport_output = transport_output

    def set_fetch_recording_audio(self, fetch_fn) -> None:
        """Set the recording audio fetcher callback."""
        self._fetch_recording_audio = fetch_fn

    def set_mute_pipeline(self, mute: bool) -> None:
        """Set the pipeline mute state.

        This controls whether user input should be muted via the CallbackUserMuteStrategy.
        When muted, the user's audio input will be blocked.

        Args:
            mute: True to mute user input, False to allow input
        """
        logger.debug(f"Setting pipeline mute state to: {mute}")
        self._mute_pipeline = mute

    async def handle_llm_text_frame(self, text: str):
        """Accumulate LLM text frames to build reference text."""
        self._current_llm_generation_reference_text += text

    def is_call_disposed(self):
        """Check whether a call has been disposed by the engine"""
        return self._call_disposed

    async def get_gathered_context(self) -> dict:
        """Get the gathered context including extracted variables."""
        return self._gathered_context.copy()

    async def _open_mcp_sessions(self) -> None:
        """Connect every MCP-category tool referenced by any workflow node.
        Failures degrade (session marked unavailable); never raises."""
        from api.services.workflow.tools.mcp_tool import (
            McpDefinitionError,
            validate_mcp_definition,
        )

        try:
            tool_uuids: set[str] = set()
            for node in self.workflow.nodes.values():
                for tu in getattr(node, "tool_uuids", None) or []:
                    tool_uuids.add(tu)
            if not tool_uuids:
                return

            organization_id = await self._get_organization_id()
            if not organization_id:
                logger.warning("Cannot open MCP sessions: organization_id missing")
                return

            tools = await db_client.get_tools_by_uuids(
                list(tool_uuids), organization_id
            )
            for tool in tools:
                if tool.category != ToolCategory.MCP.value:
                    continue
                try:
                    cfg = validate_mcp_definition(tool.definition)
                except McpDefinitionError as e:
                    logger.warning(
                        f"Skipping MCP tool '{tool.name}' ({tool.tool_uuid}): "
                        f"invalid definition: {e}"
                    )
                    continue

                credential = None
                if cfg["credential_uuid"]:
                    try:
                        credential = await db_client.get_credential_by_uuid(
                            cfg["credential_uuid"], organization_id
                        )
                    except Exception as e:
                        logger.warning(
                            f"MCP tool '{tool.name}': credential fetch failed: {e}"
                        )
                        continue

                session = McpToolSession(
                    tool_uuid=tool.tool_uuid,
                    tool_name=tool.name,
                    url=cfg["url"],
                    credential=credential,
                    tools_filter=cfg["tools_filter"],
                    timeout_secs=cfg["timeout_secs"],
                    sse_read_timeout_secs=cfg["sse_read_timeout_secs"],
                )
                await session.start()
                self._mcp_sessions[tool.tool_uuid] = session
        except Exception as e:
            logger.warning(
                f"Failed to open MCP sessions; call proceeds without MCP tools: {e}",
                exc_info=True,
            )

    async def close_mcp_sessions(self) -> None:
        """Close all open MCP tool sessions.

        Must run in the same task that ran initialize() (which opened the
        sessions via _open_mcp_sessions). The MCP client's underlying anyio
        cancel scopes are task-affine — they must be exited from the task that
        entered them — so this is invoked from _run_pipeline's finally, not
        from cleanup() (which runs in a pipecat event-handler task).
        """
        for tool_uuid, session in list(self._mcp_sessions.items()):
            try:
                await session.close()
            except Exception as e:
                logger.warning(f"Error closing MCP session {tool_uuid}: {e}")
        self._mcp_sessions = {}

    async def cleanup(self):
        """Clean up engine resources on disconnect.

        MCP tool sessions are intentionally NOT closed here — see
        close_mcp_sessions(). This method runs in a pipecat event-handler task
        (on_pipeline_finished), a different task than the one that opened the
        MCP sessions; closing them here raises "Attempted to exit cancel scope
        in a different task than it was entered in".
        """
        # Cancel any pending timeout tasks
        if (
            self._user_response_timeout_task
            and not self._user_response_timeout_task.done()
        ):
            self._user_response_timeout_task.cancel()

        # Cancel any in-flight background summarization.
        if self._context_summarization_manager:
            await self._context_summarization_manager.cleanup()
