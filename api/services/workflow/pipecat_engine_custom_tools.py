"""Custom tool management for PipecatEngine.

This module handles fetching, registering, and executing user-defined tools
during workflow execution.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from loguru import logger
from pipecat.adapters.schemas.function_schema import FunctionSchema
from pipecat.frames.frames import (
    FunctionCallResultProperties,
    TTSSpeakFrame,
)
from pipecat.services.llm_service import FunctionCallParams
from pipecat.utils.enums import EndTaskReason

from api.db import db_client
from api.enums import ToolCategory, WorkflowRunMode
from api.services.pipecat.audio_file_cache import convert_audio_file
from api.services.pipecat.audio_playback import play_audio, play_audio_loop
from api.services.pipecat.output_gate import REASON_MEDIA_PLAYBACK
from api.services.sms.fractel import (
    FracTelConfigError,
    FracTelError,
    mask_number,
    pick_from_number,
    prepare_message,
)
from api.services.sms.fractel import send_sms as send_fractel_sms
from api.services.sms.recipient import (
    RecipientResolutionError,
    resolve_call_recipient,
)
from api.services.telephony.call_transfer_manager import get_call_transfer_manager
from api.services.telephony.external_pbx import resolve_external_pbx_field_mappings
from api.services.telephony.factory import get_telephony_provider_for_run
from api.services.telephony.transfer_event_protocol import TransferContext
from api.services.workflow.tools.calculator import get_calculator_tools, safe_calculator
from api.services.workflow.tools.custom_tool import (
    execute_http_tool,
    tool_to_function_schema,
)
from api.services.workflow.tools.transfer_resolver import (
    TransferResolutionError,
    resolve_transfer_config,
)
from api.utils.template_renderer import render_template
from api.utils.url_security import validate_user_configured_service_url

if TYPE_CHECKING:
    from api.services.workflow.mcp_tool_session import McpToolSession
    from api.services.workflow.pipecat_engine import PipecatEngine


# Safe, agent-facing explanations per FracTelError.reason. Provider detail
# (HTTP status, error code/message) goes to the server log only.
_SMS_ERROR_MESSAGES = {
    "credentials_missing": "The text message tool is not configured (no FracTEL credential)",
    "credentials_invalid": "The text message provider rejected the account credentials",
    "auth_failed": "The text message provider rejected the account credentials",
    "sender_not_configured": "The text message tool has no sender number configured",
    "sender_invalid": "The text message tool's sender number is invalid",
    "recipient_invalid": "The customer's number on this call cannot receive texts",
    "empty_message": "The text message was empty",
    "provider_rejected": "The text message provider rejected the message",
    "provider_unavailable": "The text message service is temporarily unavailable",
}


# Off switch for the customer's caller ID on transfer legs, for a carrier that
# refuses a caller ID we do not own. Unset or anything else: on.
TRANSFER_CALLER_ID_ENV = "ARI_TRANSFER_PRESENT_CUSTOMER"


def transfer_caller_id(call_parties: Any) -> Optional[str]:
    """The customer's number, +1XXXXXXXXXX, for a transfer leg's caller ID.

    Without it the ARI provider falls back to ARI_TRANSFER_DEFAULT_CALLER_ID,
    our own DID, so every agent who took a transfer saw that one number and
    every Hoppwhistle call log filed the call under it. The customer is the
    same party a Send SMS tool texts (``resolve_call_recipient``): the dialed
    number on an outbound call, the caller on an inbound one. None when the
    call has no usable US number or the switch is off; the provider then keeps
    its default.
    """
    if os.environ.get(TRANSFER_CALLER_ID_ENV, "").strip().lower() in (
        "0",
        "false",
        "no",
        "off",
    ):
        return None
    try:
        number, _ = resolve_call_recipient(call_parties or {})
    except RecipientResolutionError:
        return None
    return f"+1{number}"


def _render_transfer_destination(
    destination_template: Any,
    call_context_vars: Optional[Dict[str, Any]],
    gathered_context_vars: Optional[Dict[str, Any]],
) -> str:
    """Resolve a transfer destination template into a concrete provider target."""

    initial_context = dict(call_context_vars or {})
    render_context: Dict[str, Any] = {
        **initial_context,
        "initial_context": initial_context,
        "gathered_context": dict(gathered_context_vars or {}),
    }
    rendered = render_template(destination_template, render_context)
    if rendered is None:
        return ""
    return str(rendered).strip()


def get_function_schema(
    function_name: str,
    description: str,
    *,
    properties: Dict[str, Any] | None = None,
    required: List[str] | None = None,
) -> FunctionSchema:
    """Create a FunctionSchema definition that can later be transformed into
    the provider-specific format (OpenAI, Gemini, etc.).

    The helper keeps the public signature backward-compatible – callers that
    only pass ``function_name`` and ``description`` continue to work and will
    define a parameter-less function.
    """

    return FunctionSchema(
        name=function_name,
        description=description,
        properties=properties or {},
        required=required or [],
    )


class CustomToolManager:
    """Manager for custom tool registration and execution.

    This class handles:
      1. Fetching tools from the database based on tool UUIDs
      2. Converting tools to LLM function schemas
      3. Registering tool execution handlers with the LLM
      4. Executing tools when invoked by the LLM
    """

    def __init__(self, engine: "PipecatEngine") -> None:
        self._engine = engine

    async def _play_config_message(
        self, config: dict, *, append_to_context: bool = False
    ) -> bool:
        """Play a message from tool config — text or pre-recorded audio.

        Returns True if a message was queued, False otherwise.
        """
        message_type = config.get("messageType", "none")

        if message_type == "audio":
            recording_pk = config.get("audioRecordingId")
            if recording_pk and self._engine._fetch_recording_audio:
                result = await self._engine._fetch_recording_audio(
                    recording_pk=int(recording_pk)
                )
                if result:
                    await play_audio(
                        result.audio,
                        sample_rate=self._engine._audio_config.pipeline_sample_rate
                        if self._engine._audio_config
                        else 16000,
                        queue_frame=self._engine._transport_output.queue_frame,
                        transcript=result.transcript,
                        persist_to_logs=True,
                    )
                    return True
                else:
                    logger.warning(f"Failed to fetch recording pk={recording_pk}")
            return False

        if message_type == "custom":
            custom_message = config.get("customMessage", "")
            if custom_message:
                await self._engine.task.queue_frame(
                    TTSSpeakFrame(
                        custom_message,
                        append_to_context=append_to_context,
                        persist_to_logs=True,
                    )
                )
                return True

        return False

    async def get_organization_id(self) -> Optional[int]:
        """Get the organization ID from the engine (shared cache)."""
        return await self._engine._get_organization_id()

    @property
    def quantum_internal(self) -> bool:
        return self._engine._call_context_vars.get("quantum_internal_session") is True

    async def get_tool_schemas(
        self,
        tool_uuids: list[str],
        mcp_tool_filters: Optional[dict[str, list[str]]] = None,
    ) -> list[FunctionSchema]:
        """Fetch custom tools and convert them to function schemas.

        Args:
            tool_uuids: List of tool UUIDs to fetch
            mcp_tool_filters: Optional per-node filter mapping tool_uuid → list of
                raw MCP tool names to expose. None (default) exposes all tools.
                Empty dict or entry with [] suppresses all tools for that uuid.

        Returns:
            List of FunctionSchema objects for LLM
        """
        if self.quantum_internal:
            from api.services.workflow.quantum_gateway_tools import tool_definitions

            return [
                get_function_schema(
                    name, description, properties=properties, required=required
                )
                for name, description, properties, required in tool_definitions()
            ]
        organization_id = await self.get_organization_id()
        if not organization_id:
            logger.warning("Cannot fetch custom tools: organization_id not available")
            return []

        try:
            tools = await db_client.get_tools_by_uuids(tool_uuids, organization_id)

            schemas: list[FunctionSchema] = []
            for tool in tools:
                if tool.category == ToolCategory.CALCULATOR.value:
                    # Built-in calculator: return pre-defined schemas
                    for tool_def in get_calculator_tools():
                        func = tool_def["function"]
                        schemas.append(
                            get_function_schema(
                                func["name"],
                                func["description"],
                                properties=func["parameters"]["properties"],
                                required=func["parameters"]["required"],
                            )
                        )
                    continue

                if tool.category == ToolCategory.MCP.value:
                    session = self._engine._mcp_sessions.get(tool.tool_uuid)
                    if session is None or not session.available:
                        logger.warning(
                            f"MCP tool '{tool.name}' ({tool.tool_uuid}) "
                            f"unavailable; skipping"
                        )
                        continue
                    allowed = (
                        None
                        if mcp_tool_filters is None
                        else set(mcp_tool_filters.get(tool.tool_uuid, []))
                    )
                    # Sorted by name: an MCP server is free to list its tools
                    # in any order, and a tool list that reshuffles between
                    # calls changes the serialized request prefix and misses
                    # the provider's prompt cache every time.
                    schemas.extend(
                        sorted(session.function_schemas(allowed), key=lambda s: s.name)
                    )
                    continue

                raw_schema = tool_to_function_schema(tool)
                function_name = raw_schema["function"]["name"]

                # Convert to FunctionSchema object for compatibility with update_llm_context
                func_schema = get_function_schema(
                    function_name,
                    raw_schema["function"]["description"],
                    properties=raw_schema["function"]["parameters"].get(
                        "properties", {}
                    ),
                    required=raw_schema["function"]["parameters"].get("required", []),
                )
                schemas.append(func_schema)

            logger.debug(
                f"Loaded {len(schemas)} custom tools for node: "
                f"{[s.name for s in schemas]}"
            )
            return schemas

        except Exception as e:
            logger.error(f"Failed to fetch custom tools: {e}")
            return []

    async def register_handlers(
        self,
        tool_uuids: list[str],
        mcp_tool_filters: Optional[dict[str, list[str]]] = None,
    ) -> None:
        """Register custom tool execution handlers with the LLM.

        Args:
            tool_uuids: List of tool UUIDs to register handlers for
            mcp_tool_filters: Optional per-node filter mapping tool_uuid → list of
                raw MCP tool names to expose. None (default) exposes all tools.
                Empty dict or entry with [] suppresses all tools for that uuid.
        """
        if self.quantum_internal:
            from api.services.workflow.quantum_gateway_tools import (
                invoke_quantum_tool,
                tool_definitions,
            )

            def make_handler(tool_name):
                async def handler(params: FunctionCallParams):
                    result = await invoke_quantum_tool(
                        self._engine,
                        await self.get_organization_id(),
                        tool_name,
                        params.arguments or {},
                    )
                    await params.result_callback(result)

                return handler

            for name, _, _, _ in tool_definitions():
                self._engine.llm.register_function(
                    name, make_handler(name), timeout_secs=15.0
                )
            return
        organization_id = await self.get_organization_id()
        if not organization_id:
            logger.warning(
                "Cannot register custom tool handlers: organization_id not available"
            )
            return

        try:
            tools = await db_client.get_tools_by_uuids(tool_uuids, organization_id)

            for tool in tools:
                if tool.category == ToolCategory.CALCULATOR.value:
                    self._register_calculator_handler()
                    logger.debug(
                        f"Registered calculator tool handler "
                        f"(tool_uuid: {tool.tool_uuid})"
                    )
                    continue

                if tool.category == ToolCategory.MCP.value:
                    session = self._engine._mcp_sessions.get(tool.tool_uuid)
                    if session is None or not session.available:
                        logger.warning(
                            f"MCP tool '{tool.name}' ({tool.tool_uuid}) "
                            f"unavailable; skipping handler registration"
                        )
                        continue
                    allowed = (
                        None
                        if mcp_tool_filters is None
                        else set(mcp_tool_filters.get(tool.tool_uuid, []))
                    )
                    mcp_schemas = session.function_schemas(allowed)
                    for fs in mcp_schemas:
                        self._engine.llm.register_function(
                            fs.name,
                            self._create_mcp_handler(session, fs.name),
                            timeout_secs=session.call_timeout_secs,
                        )
                    logger.debug(
                        f"Registered {len(mcp_schemas)} MCP "
                        f"handlers for tool '{tool.name}' ({tool.tool_uuid})"
                    )
                    continue

                schema = tool_to_function_schema(tool)
                function_name = schema["function"]["name"]

                # Create and register the handler
                handler, timeout_secs = self._create_handler(tool, function_name)
                # End-call and transfer-call tools are workflow-control
                # boundaries even though they do not necessarily select another
                # graph node. Give them the same ordering guarantees as an
                # explicit node-transition function.
                is_node_transition = tool.category in {
                    ToolCategory.END_CALL.value,
                    ToolCategory.TRANSFER_CALL.value,
                } or (
                    # Play Audio moves the workflow on itself in a node with a
                    # transition_on_playback_complete edge.
                    tool.category == ToolCategory.PLAY_AUDIO.value
                    and self._engine.playback_transition_edge() is not None
                )
                self._engine.llm.register_function(
                    function_name,
                    handler,
                    timeout_secs=timeout_secs,
                    is_node_transition=is_node_transition,
                )

                logger.debug(
                    f"Registered custom tool handler: {function_name} "
                    f"(tool_uuid: {tool.tool_uuid})"
                )

        except Exception as e:
            logger.error(f"Failed to register custom tool handlers: {e}")

    def _create_handler(self, tool: Any, function_name: str):
        """Create a handler function for a tool based on its category.

        Args:
            tool: The ToolModel instance
            function_name: The function name used by the LLM

        Returns:
            Async handler function for the tool
        """
        timeout_secs: Optional[float] = None

        if tool.category == ToolCategory.END_CALL.value:
            handler = self._create_end_call_handler(tool, function_name)
        elif tool.category == ToolCategory.TRANSFER_CALL.value:
            timeout_secs = self._transfer_handler_timeout_secs(tool)
            handler = self._create_transfer_call_handler(tool, function_name)
        elif tool.category == ToolCategory.PLAY_AUDIO.value:
            # Covers downloading + transcoding the file; playback itself is
            # queued — except terminal-chain tools, which wait out the audio.
            cfg = (tool.definition or {}).get("config", {}) or {}
            waits_out_audio = (
                cfg.get("terminal_chain")
                or self._engine.playback_transition_edge() is not None
            )
            timeout_secs = 900.0 if waits_out_audio else 60.0
            handler = self._create_play_audio_handler(tool, function_name)
        elif tool.category == ToolCategory.SEND_SMS.value:
            # 10s per request x (1 + 3 retries) plus backoff, plus token fetch.
            timeout_secs = 60.0
            handler = self._create_send_sms_handler(tool, function_name)
        else:
            timeout_ms = ((tool.definition or {}).get("config", {}) or {}).get(
                "timeout_ms", 5000
            )
            timeout_secs = float(timeout_ms) / 1000
            handler = self._create_http_tool_handler(tool, function_name)

        return handler, timeout_secs

    def _transfer_handler_timeout_secs(self, tool: Any) -> float:
        config = (tool.definition or {}).get("config", {}) or {}
        try:
            transfer_timeout = int(config.get("timeout", 30))
        except (TypeError, ValueError):
            transfer_timeout = 30
        transfer_timeout = min(max(transfer_timeout, 5), 120)

        resolver_timeout = 0.0
        resolver = config.get("resolver")
        if config.get("destination_source", "static") == "dynamic" and isinstance(
            resolver, dict
        ):
            try:
                resolver_timeout = float(resolver.get("timeout_ms", 3000)) / 1000.0
            except (TypeError, ValueError):
                resolver_timeout = 3.0
            resolver_timeout = min(max(resolver_timeout, 0.5), 5.0)

        return float(transfer_timeout) + resolver_timeout + 15.0

    def _register_calculator_handler(self) -> None:
        """Register the built-in calculator function with the LLM."""

        async def calculate_func(function_call_params: FunctionCallParams) -> None:
            logger.info("LLM Function Call EXECUTED: safe_calculator")
            logger.info(f"Arguments: {function_call_params.arguments}")
            try:
                expr = function_call_params.arguments.get("expression", "")
                result = safe_calculator(expr)
                await function_call_params.result_callback(
                    {"expression": expr, "result": result}
                )
            except Exception as e:
                await function_call_params.result_callback({"error": str(e)})

        self._engine.llm.register_function("safe_calculator", calculate_func)

    def _create_http_tool_handler(self, tool: Any, function_name: str):
        """Create a handler function for an HTTP API tool.

        Args:
            tool: The ToolModel instance
            function_name: The function name used by the LLM

        Returns:
            Async handler function for the HTTP API tool
        """

        async def http_tool_handler(
            function_call_params: FunctionCallParams,
        ) -> None:
            logger.info(f"HTTP Tool EXECUTED: {function_name}")
            logger.info(f"Arguments: {function_call_params.arguments}")

            try:
                # Queue custom message before executing the API call
                # Queue custom message (text or audio) before executing the API call
                config = tool.definition.get("config", {}) if tool.definition else {}
                custom_msg_type = config.get("customMessageType", "text")
                custom_message = config.get("customMessage", "")
                already_spoke = False
                if custom_msg_type == "audio":
                    recording_pk = config.get("customMessageRecordingId")
                    if recording_pk and self._engine._fetch_recording_audio:
                        logger.info(
                            f"Playing audio message before HTTP tool: pk={recording_pk}"
                        )
                        self._engine._queued_speech_mute_state = "waiting"
                        result = await self._engine._fetch_recording_audio(
                            recording_pk=int(recording_pk)
                        )
                        if result:
                            already_spoke = True
                            await play_audio(
                                result.audio,
                                sample_rate=self._engine._audio_config.pipeline_sample_rate
                                if self._engine._audio_config
                                else 16000,
                                queue_frame=self._engine._transport_output.queue_frame,
                                transcript=result.transcript,
                                persist_to_logs=True,
                            )
                elif custom_message:
                    logger.info(
                        f"Playing custom message before HTTP tool: {custom_message}"
                    )
                    already_spoke = True
                    self._engine._queued_speech_mute_state = "waiting"
                    await self._engine.task.queue_frame(
                        TTSSpeakFrame(
                            custom_message,
                            append_to_context=False,
                            persist_to_logs=True,
                        )
                    )

                # Fill the silence if the request outruns the filler deadline.
                # A tool with its own pre-call message has already spoken, so
                # a cue on top would just be a second line of padding.
                async with self._engine.thinking_cue(enabled=not already_spoke):
                    result = await execute_http_tool(
                        tool=tool,
                        arguments=function_call_params.arguments,
                        call_context_vars=self._engine._call_context_vars,
                        gathered_context_vars=self._engine._gathered_context,
                        organization_id=await self.get_organization_id(),
                    )

                await function_call_params.result_callback(result)

            except Exception as e:
                logger.error(f"HTTP tool '{function_name}' execution failed: {e}")
                await function_call_params.result_callback(
                    {"status": "error", "error": str(e)}
                )

        return http_tool_handler

    def _create_mcp_handler(self, session: "McpToolSession", function_name: str):
        """Create a handler that proxies an LLM function call to a live MCP
        session. Errors are returned to the LLM as structured text so the
        agent can recover verbally; the call is never crashed."""

        async def mcp_tool_handler(
            function_call_params: FunctionCallParams,
        ) -> None:
            logger.info(f"MCP Tool EXECUTED: {function_name}")
            logger.info(f"Arguments: {function_call_params.arguments}")
            try:
                # MCP tools have no per-tool pre-call message to configure, so
                # without a cue a slow server is pure dead air.
                async with self._engine.thinking_cue():
                    result = await session.call(
                        function_name, function_call_params.arguments or {}
                    )
                await function_call_params.result_callback(result)
            except Exception as e:
                logger.error(f"MCP tool '{function_name}' failed: {e}")
                await function_call_params.result_callback(
                    {"status": "error", "error": str(e)}
                )

        return mcp_tool_handler

    def _create_play_audio_handler(self, tool: Any, function_name: str):
        """Create a handler that plays the tool's audio file (e.g. a song) to
        the caller. The bot stays silent and the caller can't barge in until
        the audio finishes; the LLM resumes on the caller's next turn.

        With ``terminal_chain`` enabled in the tool config the application also
        suppresses all model speech from the moment playback starts, waits for
        playback to actually finish, and returns control to the model *only for
        silent follow-up tool calls* (e.g. send SMS, end call). Output stays
        suppressed until the workflow moves to another node.

        When the current node has an outgoing edge flagged
        ``transition_on_playback_complete``, the model stays silent while the
        audio plays; once it finishes the workflow takes that edge and starts
        the target node's assistant turn (see
        ``PipecatEngine.transition_after_playback``).
        """
        properties = FunctionCallResultProperties(run_llm=False)

        async def play_audio_handler(
            function_call_params: FunctionCallParams,
        ) -> None:
            logger.info(f"Play Audio Tool EXECUTED: {function_name}")
            config = (tool.definition or {}).get("config", {}) or {}
            terminal = bool(config.get("terminal_chain", False))
            advance_edge = self._engine.playback_transition_edge()
            if advance_edge is not None:
                source = self._engine._current_node
                epoch = self._engine._node_epoch
                turn = self._engine._turn_key()
                if not self._engine._can_transition(source, epoch, turn):
                    await function_call_params.result_callback(
                        {"status": "rejected"},
                        properties=FunctionCallResultProperties(run_llm=False),
                    )
                    return
                self._engine._transition_busy = True
            try:
                audio_url = config.get("audio_url", "")
                validate_user_configured_service_url(audio_url, field_name="audio_url")
                sample_rate = (
                    self._engine._audio_config.pipeline_sample_rate
                    if self._engine._audio_config
                    else 16000
                )
                # ponytail: fetched + transcoded per invocation; cache by URL if
                # the download delay before playback becomes noticeable.
                audio = await convert_audio_file(audio_url, sample_rate, "pcm")
                if not audio:
                    raise RuntimeError(f"could not load audio from {audio_url}")

                if advance_edge is not None:
                    await self._play_then_take_edge(
                        audio,
                        sample_rate,
                        advance_edge,
                        function_call_params,
                        source,
                        epoch,
                        turn,
                    )
                    return

                if terminal:
                    # Application state, not a prompt, keeps the model silent.
                    self._engine.suppress_conversation_output()
                    self._engine.begin_playback_wait()
                self._engine._queued_speech_mute_state = "waiting"
                await play_audio(
                    audio,
                    sample_rate=sample_rate,
                    queue_frame=self._engine._transport_output.queue_frame,
                )
                if terminal:
                    duration = len(audio) / 2 / sample_rate
                    await self._engine.wait_for_playback_complete(duration + 5.0)
                    # Deterministic: the model may now run the next tool call,
                    # but cannot speak (output gate is suppressed).
                    await function_call_params.result_callback(
                        {"status": "success", "action": "playback_complete"}
                    )
                    return
                await function_call_params.result_callback(
                    {"status": "success", "action": "playing_audio"},
                    properties=properties,
                )
            except Exception as e:
                logger.error(f"Play audio tool '{function_name}' failed: {e}")
                await function_call_params.result_callback(
                    {"status": "error", "error": str(e)}
                )

            finally:
                if advance_edge is not None:
                    self._engine._transition_busy = False

        return play_audio_handler

    async def _play_then_take_edge(
        self,
        audio: bytes,
        sample_rate: int,
        edge: Any,
        function_call_params: FunctionCallParams,
        source,
        epoch,
        turn,
    ) -> None:
        """Play the audio to the end, then take ``edge`` with an assistant turn."""
        if not self._engine._still_current(source, epoch, turn):
            await function_call_params.result_callback(
                {"status": "rejected"},
                properties=FunctionCallResultProperties(run_llm=False),
            )
            return
        # Nothing the model generates may be spoken over the song.
        self._engine.suppress_conversation_output(REASON_MEDIA_PLAYBACK)
        try:
            self._engine.begin_playback_wait()
            self._engine._queued_speech_mute_state = "waiting"
            await play_audio(
                audio,
                sample_rate=sample_rate,
                queue_frame=self._engine._transport_output.queue_frame,
            )
            duration = len(audio) / 2 / sample_rate
            completed = await self._engine.wait_for_playback_complete(duration + 5.0)
        except BaseException:
            self._engine.resume_conversation_output()
            raise

        if not completed or not self._engine._still_current(source, epoch, turn):
            self._engine.resume_conversation_output()
            if not completed:
                self._engine._queued_speech_mute_state = "idle"
            await function_call_params.result_callback(
                {
                    "status": "rejected",
                    "action": "playback_timeout" if not completed else "superseded",
                },
                properties=FunctionCallResultProperties(run_llm=False),
            )
            return

        await self._engine.transition_after_playback(edge, function_call_params)

    def _create_send_sms_handler(self, tool: Any, function_name: str):
        """Create a handler that texts the customer on the current call through
        FracTEL. The LLM supplies only the message; the recipient comes from
        the call's own setup context (``engine._call_parties``)."""

        async def send_sms_handler(
            function_call_params: FunctionCallParams,
        ) -> None:
            workflow_run_id = self._engine._workflow_run_id
            args = function_call_params.arguments or {}
            log_ctx = (
                f"tool='{function_name}' workflow_run_id={workflow_run_id} "
                f"provider=fractel"
            )
            logger.info(f"Send SMS Tool EXECUTED: {log_ctx}")
            if args.get("to"):
                # Older prompts/contexts may still pass a number; it is never used.
                logger.warning(
                    f"Send SMS ignoring LLM-supplied recipient "
                    f"{mask_number(str(args['to']))}: {log_ctx}"
                )

            recipient = from_number = None
            try:
                recipient, source_key = resolve_call_recipient(
                    self._engine._call_parties
                )
                config = (tool.definition or {}).get("config", {}) or {}
                organization_id = await self.get_organization_id()
                credential_uuid = config.get("credential_uuid")
                credential = (
                    await db_client.get_credential_by_uuid(
                        credential_uuid, organization_id
                    )
                    if credential_uuid and organization_id
                    else None
                )
                if not credential or credential.credential_type != "basic_auth":
                    raise FracTelConfigError(
                        "SMS tool has no valid Basic Auth credential configured",
                        reason="credentials_missing",
                    )
                data = credential.credential_data or {}
                from_number = pick_from_number(config.get("from_numbers") or [])
                logger.info(
                    f"Send SMS resolved recipient={mask_number(recipient)} "
                    f"(from {source_key}) sender={from_number}: {log_ctx}"
                )
                message_id = await send_fractel_sms(
                    username=data.get("username", ""),
                    password=data.get("password", ""),
                    from_number=from_number,
                    to_number=recipient,
                    message=prepare_message(
                        str(args.get("message", "")),
                        config.get("append_links") or [],
                    ),
                )
                await function_call_params.result_callback(
                    {"status": "success", "message_id": message_id}
                )
            except RecipientResolutionError as e:
                logger.error(
                    f"Send SMS failed: recipient resolution failed "
                    f"(source={e.source_key}, call_parties="
                    f"{sorted(self._engine._call_parties)}): {e}: {log_ctx}"
                )
                # The real cause is in the log above. Telling the model "no
                # phone number" makes it say so to the caller (or ask for one).
                await function_call_params.result_callback(
                    {
                        "status": "error",
                        "reason": "recipient_unavailable",
                        "error": (
                            "The text could not be sent right now. Tell the "
                            "caller it didn't go through. Do not ask for or "
                            "mention a phone number."
                        ),
                    }
                )
            except FracTelError as e:
                logger.error(
                    f"Send SMS failed: reason={e.reason} "
                    f"recipient={mask_number(recipient)} sender={from_number} "
                    f"http_status={e.status_code} provider_code={e.provider_code} "
                    f"provider_message={e.provider_message!r} error={e}: {log_ctx}"
                )
                await function_call_params.result_callback(
                    {
                        "status": "error",
                        "reason": e.reason,
                        "error": _SMS_ERROR_MESSAGES.get(
                            e.reason, "Could not send the text message"
                        ),
                    }
                )
            except Exception as e:
                logger.exception(
                    f"Send SMS failed unexpectedly "
                    f"({type(e).__name__}: {e}) recipient={mask_number(recipient)} "
                    f"sender={from_number}: {log_ctx}"
                )
                await function_call_params.result_callback(
                    {
                        "status": "error",
                        "reason": "internal_error",
                        "error": "Could not send the text message",
                    }
                )

        return send_sms_handler

    def _create_end_call_handler(self, tool: Any, function_name: str):
        """Create a handler function for an end call tool.

        Args:
            tool: The ToolModel instance
            function_name: The function name used by the LLM

        Returns:
            Async handler function for the end call tool
        """
        # Don't run LLM after end call - we're terminating
        properties = FunctionCallResultProperties(run_llm=False)

        async def end_call_handler(
            function_call_params: FunctionCallParams,
        ) -> None:
            logger.info(f"End Call Tool EXECUTED: {function_name}")

            try:
                # Get the end call configuration
                config = tool.definition.get("config", {})

                # Handle end call reason if enabled
                end_call_reason_enabled = config.get("endCallReason", False)
                end_reason = (function_call_params.arguments or {}).get("end_reason")
                if end_reason:
                    self._engine._gathered_context["end_reason"] = end_reason
                if end_call_reason_enabled:
                    reason = (
                        (function_call_params.arguments or {}).get("reason")
                        or self._engine._gathered_context.get("call_disposition")
                        or "end_call_tool"
                    )
                    logger.info(f"End call reason: {reason}")
                    self._engine._gathered_context["call_disposition"] = reason
                    call_tags = self._engine._gathered_context.get("call_tags", [])
                    if "end_call_tool" not in call_tags:
                        call_tags.append("end_call_tool")
                    self._engine._gathered_context["call_tags"] = call_tags

                # Send result callback first
                await function_call_params.result_callback(
                    {"status": "success", "action": "ending_call"},
                    properties=properties,
                )

                played = await self._play_config_message(config)
                if played:
                    # End the call after the message (not immediately)
                    await self._engine.end_call_with_reason(
                        EndTaskReason.END_CALL_TOOL_REASON.value,
                        abort_immediately=False,
                    )
                else:
                    # No message - end call immediately
                    logger.info("Ending call immediately (no goodbye message)")
                    await self._engine.end_call_with_reason(
                        EndTaskReason.END_CALL_TOOL_REASON.value, abort_immediately=True
                    )

            except Exception as e:
                logger.error(f"End call tool '{function_name}' execution failed: {e}")
                # Still try to end the call even if there's an error
                await self._engine.end_call_with_reason(
                    EndTaskReason.UNEXPECTED_ERROR.value, abort_immediately=True
                )

        return end_call_handler

    def _create_transfer_call_handler(self, tool: Any, function_name: str):
        """Create a handler function for a transfer call tool.

        Args:
            tool: The ToolModel instance
            function_name: The function name used by the LLM

        Returns:
            Async handler function for the transfer call tool
        """

        properties = FunctionCallResultProperties(run_llm=False)

        async def transfer_call_handler(
            function_call_params: FunctionCallParams,
        ) -> None:
            logger.info(f"Transfer Call Tool EXECUTED: {function_name}")

            # Never hand a licensed agent a voicemail box, call screener or
            # answering bot.
            hygiene = getattr(self._engine, "call_hygiene", None)
            machine_detected = getattr(hygiene, "machine_detected", False) is True
            answering_bot = getattr(hygiene, "answering_bot", False) is True
            screener_hold = getattr(hygiene, "screener_hold", False) is True
            if machine_detected or answering_bot or screener_hold:
                logger.info(
                    "Blocking transfer: machine answered "
                    f"(machine_detected={machine_detected}, "
                    f"answering_bot={answering_bot}, screener_hold={screener_hold})"
                )
                await function_call_params.result_callback(
                    {
                        "status": "failed",
                        "action": "transfer_blocked",
                        "reason": "machine_answered",
                    },
                    properties=properties,
                )
                await self._engine.end_call_for_hygiene(
                    disposition=(
                        "answering_bot" if answering_bot else "voicemail_detected"
                    ),
                    tag="transfer_blocked_machine",
                    abort_immediately=True,
                )
                return

            logger.info(
                "Transfer call arguments received "
                f"argument_keys={list((function_call_params.arguments or {}).keys())}"
            )

            try:
                # Get the transfer call configuration
                config = tool.definition.get("config", {})
                destination = config.get("destination", "")
                timeout_seconds = config.get("timeout", 30)

                # Check if this is a WebRTC call - transfers are not supported
                workflow_run = await db_client.get_workflow_run_by_id(
                    self._engine._workflow_run_id
                )
                if workflow_run.mode == WorkflowRunMode.TEXTCHAT.value:
                    textchat_error_result = {
                        "status": "failed",
                        "message": "I'm sorry, but call transfers are not available in text chat tests.",
                        "action": "transfer_failed",
                        "reason": "textchat_not_supported",
                    }
                    await self._handle_transfer_result(
                        textchat_error_result, function_call_params, properties
                    )
                    return
                if workflow_run.mode in [
                    WorkflowRunMode.WEBRTC.value,
                    WorkflowRunMode.SMALLWEBRTC.value,
                ]:
                    webrtc_error_result = {
                        "status": "failed",
                        "message": "I'm sorry, but call transfers are not available for web calls. Please try a telephony call.",
                        "action": "transfer_failed",
                        "reason": "webrtc_not_supported",
                    }
                    await self._handle_transfer_result(
                        webrtc_error_result, function_call_params, properties
                    )
                    return

                # Get organization ID for resolver/provider configuration
                organization_id = await self.get_organization_id()
                if not organization_id:
                    validation_error_result = {
                        "status": "failed",
                        "message": "I'm sorry, there's an issue with this call transfer. Please contact support.",
                        "action": "transfer_failed",
                        "reason": "no_organization_id",
                    }
                    await self._handle_transfer_result(
                        validation_error_result, function_call_params, properties
                    )
                    return

                external_pbx_call = (
                    getattr(workflow_run, "initial_context", None) or {}
                ).get("external_pbx_call")
                # Compatibility for calls that started before the migration.
                external_pbx_call = external_pbx_call or (
                    getattr(workflow_run, "initial_context", None) or {}
                ).get("upstream_pbx")
                if external_pbx_call:
                    # Context-to-in-group and lead-field mappings must see the
                    # final conversation-derived values.
                    await self._engine.perform_final_variable_extraction()

                resolver = config.get("resolver") if isinstance(config, dict) else None
                is_dynamic_transfer = config.get(
                    "destination_source", "static"
                ) == "dynamic" and isinstance(resolver, dict)

                if is_dynamic_transfer and resolver.get("wait_message"):
                    await self._engine.task.queue_frame(
                        TTSSpeakFrame(
                            str(resolver["wait_message"]),
                            append_to_context=False,
                            persist_to_logs=True,
                        )
                    )

                try:
                    resolved_transfer = await resolve_transfer_config(
                        tool=tool,
                        config=config,
                        arguments=function_call_params.arguments or {},
                        call_context_vars=self._engine._call_context_vars,
                        gathered_context_vars=self._engine._gathered_context,
                        organization_id=organization_id,
                        workflow_run_id=self._engine._workflow_run_id,
                    )
                    destination = resolved_transfer.destination
                    timeout_seconds = resolved_transfer.timeout_seconds
                except TransferResolutionError as e:
                    validation_error_result = {
                        "status": "failed",
                        "message": e.llm_message
                        or "I'm sorry, but I couldn't find a valid destination for this transfer.",
                        "action": "transfer_failed",
                        "reason": e.reason,
                    }
                    await self._handle_transfer_result(
                        validation_error_result, function_call_params, properties
                    )
                    return

                if (
                    resolved_transfer.source == "context_mapping"
                    and not external_pbx_call
                ):
                    await self._handle_transfer_result(
                        {
                            "status": "failed",
                            "message": (
                                "This call did not arrive through the configured "
                                "external PBX."
                            ),
                            "action": "transfer_failed",
                            "reason": "external_pbx_call_required",
                        },
                        function_call_params,
                        properties,
                    )
                    return

                # Validate destination phone number
                if not destination or not destination.strip():
                    validation_error_result = {
                        "status": "failed",
                        "message": "I'm sorry, but I don't have a phone number configured for the transfer. Please contact support to set up call transfer.",
                        "action": "transfer_failed",
                        "reason": "no_destination",
                    }
                    await self._handle_transfer_result(
                        validation_error_result, function_call_params, properties
                    )
                    return

                provider = await get_telephony_provider_for_run(
                    workflow_run, organization_id
                )

                if resolved_transfer.message:
                    await self._engine.task.queue_frame(
                        TTSSpeakFrame(
                            resolved_transfer.message,
                            append_to_context=False,
                            persist_to_logs=True,
                        )
                    )
                else:
                    await self._play_config_message(config)

                if external_pbx_call:
                    workflow_configurations = (
                        await db_client.get_workflow_run_configurations(
                            self._engine._workflow_run_id, organization_id
                        )
                    )
                    field_updates = resolve_external_pbx_field_mappings(
                        self._engine._gathered_context,
                        workflow_configurations.get("external_pbx_field_mappings", []),
                    )
                    external_result = await provider.transfer_external_pbx_call(
                        identity=external_pbx_call,
                        destination=destination,
                        field_updates=field_updates,
                    )
                    if external_result is not None:
                        if external_result.get("status") == "success":
                            self._engine._gathered_context[
                                "external_pbx_transferred"
                            ] = True
                            await db_client.update_workflow_run(
                                run_id=self._engine._workflow_run_id,
                                gathered_context={"external_pbx_transferred": True},
                            )
                            await function_call_params.result_callback(
                                external_result, properties=properties
                            )
                            # Let VICIdial redirect the customer out of its
                            # conference before Dograh tears down the local leg.
                            await asyncio.sleep(4)
                            await self._engine.end_call_with_reason(
                                EndTaskReason.END_CALL_TOOL_REASON.value,
                                abort_immediately=True,
                            )
                        else:
                            await self._handle_transfer_result(
                                {
                                    **external_result,
                                    "action": "transfer_failed",
                                },
                                function_call_params,
                                properties,
                            )
                        return

                if not provider.supports_transfers() or not provider.validate_config():
                    validation_error_result = {
                        "status": "failed",
                        "message": "I'm sorry, there's an issue with this call transfer. Please contact support.",
                        "action": "transfer_failed",
                        "reason": "provider_does_not_support_transfer",
                    }
                    await self._handle_transfer_result(
                        validation_error_result, function_call_params, properties
                    )
                    return

                original_call_sid = workflow_run.gathered_context.get("call_id")

                # Generate a unique transfer ID for tracking this transfer
                transfer_id = str(uuid.uuid4())

                # Compute conference name from original call SID
                conference_name = f"transfer-{original_call_sid}"

                # Store initial transfer context in Redis before provider call to avoid race condition
                call_transfer_manager = await get_call_transfer_manager()
                transfer_context = TransferContext(
                    transfer_id=transfer_id,
                    call_sid=None,  # Will be updated after provider response
                    target_number=destination,
                    tool_uuid=tool.tool_uuid,
                    original_call_sid=original_call_sid,
                    conference_name=conference_name,
                    initiated_at=time.time(),
                    workflow_run_id=self._engine._workflow_run_id,
                )
                await call_transfer_manager.store_transfer_context(transfer_context)

                # Mute the pipeline
                self._engine.set_mute_pipeline(True)

                # HOPWHISTLE_TRANSFER_DURATION_HOTFIX_V1
                # Disarm the AI max-duration callback before originating the
                # transfer leg. A transfer may begin near the configured hard
                # limit, and the callback must not race the successful bridge
                # swap and hang up the original customer channel.
                self._engine._transfer_handoff_started = True

                # Initiate transfer via provider with inline TwiML
                try:
                    masked_destination = (
                        f"***{destination[-4:]}" if len(destination) > 4 else "***"
                    )
                    logger.info(
                        "Transfer provider call starting "
                        f"source={resolved_transfer.source} "
                        f"resolution_id={resolved_transfer.resolution_id or ''} "
                        f"destination={masked_destination} timeout={timeout_seconds}"
                    )
                    transfer_result = await provider.transfer_call(
                        destination=destination,
                        transfer_id=transfer_id,
                        conference_name=conference_name,
                        timeout=timeout_seconds,
                        # The agent sees, and the call log records, the
                        # customer -- not our own trunk number.
                        caller_id=transfer_caller_id(self._engine._call_parties),
                    )
                except Exception as e:
                    logger.error(f"Transfer provider failed: {e}")
                    self._engine._transfer_handoff_started = False
                    self._engine.set_mute_pipeline(False)
                    await call_transfer_manager.remove_transfer_context(transfer_id)
                    provider_error_result = {
                        "status": "failed",
                        "message": f"Transfer provider failed: {e}",
                        "action": "transfer_failed",
                        "reason": "provider_error",
                    }
                    await self._handle_transfer_result(
                        provider_error_result, function_call_params, properties
                    )
                    return

                call_sid = transfer_result.get("call_sid")
                logger.info(f"Transfer call initiated successfully: {call_sid}")

                # Update transfer context with actual call_sid from provider response
                transfer_context.call_sid = call_sid
                await call_transfer_manager.store_transfer_context(transfer_context)

                # Wait for status callback completion using Redis pub/sub
                logger.info(
                    "Transfer call initiated "
                    f"destination={masked_destination} transfer_id={transfer_id}, "
                    "waiting for completion..."
                )

                # Start hold music during transfer waiting period
                hold_music_stop_event = asyncio.Event()
                hold_music_task = None

                try:
                    # Use audio config for sample rate (set during pipeline setup)
                    sample_rate = (
                        self._engine._audio_config.transport_out_sample_rate
                        if self._engine._audio_config
                        else 8000
                    )

                    logger.info(
                        f"Starting hold music at {sample_rate}Hz while waiting for transfer"
                    )

                    # Start hold music as background task
                    hold_music_task = asyncio.create_task(
                        play_audio_loop(
                            stop_event=hold_music_stop_event,
                            sample_rate=sample_rate,
                            queue_frame=self._engine._transport_output.queue_frame,
                        )
                    )

                    # Wait for transfer completion using Redis pub/sub
                    logger.info("Waiting for transfer completion via Redis pub/sub...")
                    transfer_event = (
                        await call_transfer_manager.wait_for_transfer_completion(
                            transfer_id, timeout_seconds
                        )
                    )

                except Exception as e:
                    logger.error(f"Error during transfer wait: {e}")
                    transfer_event = None

                finally:
                    # Cleanup hold music and pipeline state
                    # Transfer context cleanup is handled by respective transfer call strategies
                    logger.info(
                        "Transfer wait ended, cleaning up hold music and pipeline state"
                    )
                    hold_music_stop_event.set()
                    if hold_music_task:
                        await hold_music_task
                    self._engine.set_mute_pipeline(False)

                # Handle result (after cleanup)
                if transfer_event:
                    final_result = transfer_event.to_result_dict()
                    await self._handle_transfer_result(
                        final_result, function_call_params, properties
                    )
                else:
                    logger.error(
                        f"Transfer call timed out or failed after {timeout_seconds} seconds"
                    )
                    # Don't leave a destination that answers late alone in
                    # the transfer conference.
                    try:
                        await provider.cancel_transfer_call(call_sid)
                        await call_transfer_manager.remove_transfer_context(transfer_id)
                    except Exception as cancel_error:
                        logger.error(
                            f"Failed to clean up transfer leg {call_sid}: {cancel_error}"
                        )
                    timeout_result = {
                        "status": "failed",
                        "message": "I'm sorry, but the call is taking longer than expected to connect. The person might not be available right now. Please try calling back later.",
                        "action": "transfer_failed",
                        "reason": "timeout",
                    }
                    await self._handle_transfer_result(
                        timeout_result, function_call_params, properties
                    )

            except Exception as e:
                logger.error(
                    f"Transfer call tool '{function_name}' execution failed: {e}"
                )
                self._engine._transfer_handoff_started = False
                self._engine.set_mute_pipeline(False)

                # Handle generic exception with user-friendly message
                exception_result = {
                    "status": "failed",
                    "message": "I'm sorry, but something went wrong while trying to transfer your call. Please try again later or contact support if the problem persists.",
                    "action": "transfer_failed",
                    "reason": "execution_error",
                }

                await self._handle_transfer_result(
                    exception_result, function_call_params, properties
                )

        return transfer_call_handler

    def _record_transfer_attempt(self, action: str, result: dict) -> None:
        """Keep each transfer outcome in gathered context (``transfer_attempts``).

        Persisted with the run, so post-call reporting (webhooks, integrations)
        can say how many transfers were tried and why each one failed, which
        the call disposition alone cannot.
        """
        if action not in ("destination_answered", "transfer_failed"):
            return
        attempts = self._engine._gathered_context.setdefault("transfer_attempts", [])
        if not isinstance(attempts, list):
            return
        attempts.append(
            {
                "status": "transfer_success"
                if action == "destination_answered"
                else "transfer_failed",
                "reason": None
                if action == "destination_answered"
                else str(result.get("reason") or "unknown"),
                "at": datetime.now(UTC).isoformat(),
            }
        )

    async def _handle_transfer_result(
        self, result: dict, function_call_params, properties
    ):
        """Handle transfer call outcomes from any telephony provider (Twilio, ARI, etc).

        This method is provider-agnostic and processes standardized result dictionaries
        from transfer completion events, validation failures, timeouts, and errors.

        Args:
            result: Standardized result dict with keys: action, status, reason, message
            function_call_params: LLM function call parameters for response callback
            properties: Function call result properties (e.g., run_llm setting)
        """
        action = result.get("action", "")
        status = result.get("status", "")

        logger.info(f"Handling transfer result: action={action}, status={status}")
        self._record_transfer_attempt(action, result)

        # HOPWHISTLE_TRANSFER_DURATION_HOTFIX_V1
        # A failed or timed-out transfer returns ownership to the AI, so the
        # normal duration policy is re-enabled. A successful handoff leaves the
        # marker set and the AI timer can no longer tear down the human call.
        if action == "transfer_failed":
            self._engine._transfer_handoff_started = False

        if action == "destination_answered":
            # Transfer destination answered - proceeding with bridge swap/conference join
            conference_id = result.get("conference_id")
            original_call_sid = result.get("original_call_sid")
            transfer_call_sid = result.get("transfer_call_sid")

            logger.info(
                f"Transfer destination answered! Conference/Bridge: {conference_id}, "
                f"Original: {original_call_sid}, Transfer: {transfer_call_sid}"
            )

            # Inform LLM of success and end the call (no further LLM processing needed)
            response_properties = FunctionCallResultProperties(run_llm=False)
            await function_call_params.result_callback(
                {
                    "status": "transfer_success",
                    "message": "Transfer destination answered - connecting calls",
                    "conference_id": conference_id,
                },
                properties=response_properties,
            )

            # End pipeline - providers complete bridge swap/conference join as final transfer leg
            await self._engine.end_call_with_reason(
                EndTaskReason.TRANSFER_CALL.value, abort_immediately=False
            )

        elif action == "transfer_failed":
            # Transfer failed - let LLM inform user with error details
            reason = result.get("reason", "unknown")
            logger.info(f"Transfer failed ({reason}), informing user via LLM")

            await function_call_params.result_callback(
                {
                    "status": "transfer_failed",
                    "reason": reason,
                    "message": result.get("message") or "Transfer failed",
                }
            )
        else:
            # Unknown action, treat as generic success
            logger.warning(f"Unknown transfer action: {action}, treating as success")
            await function_call_params.result_callback(result)
