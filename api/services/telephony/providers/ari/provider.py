"""
Asterisk ARI (Asterisk REST Interface) implementation of the TelephonyProvider interface.

Uses ARI REST API to originate calls into a Stasis application.
The ARI WebSocket event listener runs as a separate process (ari_manager.py).
"""

import asyncio
import json
import os
from typing import TYPE_CHECKING, Any, Dict, List, Optional
from urllib.parse import urlparse

import aiohttp
from fastapi import HTTPException
from loguru import logger

from api.db import db_client
from api.enums import TelephonyCallStatus, WorkflowRunMode
from api.services.telephony.base import (
    CallInitiationResult,
    NormalizedInboundData,
    TelephonyProvider,
)
from api.services.telephony.providers.ari.dialing import (
    outbound_caller_id,
    outbound_endpoint,
    transfer_endpoint,
)
from api.services.telephony.providers.ari.external_pbx import create_adapter
from api.services.telephony.providers.ari.stir_shaken import identity_variables

if TYPE_CHECKING:
    from fastapi import WebSocket


class ARIProvider(TelephonyProvider):
    """
    Asterisk ARI implementation of TelephonyProvider.

    Uses ARI REST API for call control and relies on a separate
    ari_manager process for WebSocket event listening.
    """

    PROVIDER_NAME = WorkflowRunMode.ARI.value
    WEBHOOK_ENDPOINT = None  # ARI uses WebSocket events, not webhooks

    def __init__(self, config: Dict[str, Any]):
        """
        Initialize ARIProvider with configuration.

        Args:
            config: Dictionary containing:
                - ari_endpoint: ARI base URL (e.g., http://asterisk:8088)
                - app_name: Stasis application name
                - app_password: ARI user password
                - from_numbers: List of SIP extensions/numbers (optional)
        """
        self.ari_endpoint = config.get("ari_endpoint", "").rstrip("/")
        self.app_name = config.get("app_name", "")
        self.app_password = config.get("app_password", "")
        self.from_numbers = config.get("from_numbers", [])
        self.external_pbx_adapter = create_adapter(config.get("external_pbx"))

        if isinstance(self.from_numbers, str):
            self.from_numbers = [self.from_numbers]

        # "fractel" (default) or "mash" (through the PVN SBC).
        self.outbound_carrier = config.get("outbound_carrier") or "fractel"
        # Caller-ID slots from the config itself instead of the phone-number
        # table (Mash: the SBC's DID pool; the SBC sets the real caller ID).
        if config.get("pool_numbers"):
            self.from_numbers = list(config["pool_numbers"])

        self.base_url = f"{self.ari_endpoint}/ari"

    def _get_auth(self) -> aiohttp.BasicAuth:
        """Generate BasicAuth for ARI API requests."""
        return aiohttp.BasicAuth(self.app_name, self.app_password)

    async def initiate_call(
        self,
        to_number: str,
        webhook_url: str,
        workflow_run_id: Optional[int] = None,
        from_number: Optional[str] = None,
        **kwargs: Any,
    ) -> CallInitiationResult:
        """
        Initiate an outbound call via ARI.

        Creates a channel in Asterisk using the ARI channels endpoint.
        The channel is placed into the Stasis application where
        the ari_manager will receive the StasisStart event.
        """
        if not self.validate_config():
            raise ValueError("ARI provider not properly configured")

        endpoint = f"{self.base_url}/channels"

        # to_number can be a dial string, a SIP URI or an extension.
        sip_endpoint = outbound_endpoint(
            to_number, from_number, carrier=self.outbound_carrier
        )

        # Prepare channel creation data
        params = {
            "endpoint": sip_endpoint,
            "app": self.app_name,
            "appArgs": ",".join(
                filter(
                    None,
                    [
                        f"workflow_run_id={workflow_run_id}",
                        f"workflow_id={kwargs.get('workflow_id', '')}",
                    ],
                )
            ),
        }

        if from_number:
            params["callerId"] = outbound_caller_id(
                from_number, carrier=self.outbound_carrier
            )

        logger.info(
            f"[ARI] Initiating call to {sip_endpoint} "
            f"via app={self.app_name}, workflow_run_id={workflow_run_id}"
        )

        # STIR/SHAKEN Identity header for FracTEL-bound calls, when enabled.
        identity = identity_variables(sip_endpoint, from_number)

        async with aiohttp.ClientSession() as session:
            async with session.post(
                endpoint,
                params=params,
                json={"variables": identity} if identity else None,
                auth=self._get_auth(),
            ) as response:
                response_text = await response.text()

                if response.status != 200:
                    logger.error(
                        f"[ARI] Channel creation failed: "
                        f"HTTP {response.status} - {response_text}"
                    )
                    raise HTTPException(
                        status_code=response.status,
                        detail=f"Failed to create ARI channel: {response_text}",
                    )

                response_data = json.loads(response_text)
                channel_id = response_data.get("id", "")

                logger.info(
                    f"[ARI] Channel created: {channel_id} "
                    f"state={response_data.get('state')}"
                )

                return CallInitiationResult(
                    call_id=channel_id,
                    status=response_data.get("state", "created"),
                    caller_number=from_number,
                    provider_metadata={
                        "call_id": channel_id,
                        "channel_name": response_data.get("name", ""),
                    },
                    raw_response=response_data,
                )

    async def get_call_status(self, call_id: str) -> Dict[str, Any]:
        """Get channel status from ARI."""
        if not self.validate_config():
            raise ValueError("ARI provider not properly configured")

        endpoint = f"{self.base_url}/channels/{call_id}"

        async with aiohttp.ClientSession() as session:
            async with session.get(endpoint, auth=self._get_auth()) as response:
                if response.status != 200:
                    error_data = await response.text()
                    raise Exception(f"Failed to get channel status: {error_data}")
                return await response.json()

    async def get_available_phone_numbers(self) -> List[str]:
        """Return configured extensions/numbers."""
        return self.from_numbers

    def validate_config(self) -> bool:
        """Validate ARI configuration."""
        return bool(self.ari_endpoint and self.app_name and self.app_password)

    async def verify_webhook_signature(
        self, url: str, params: Dict[str, Any], signature: str
    ) -> bool:
        """ARI does not use webhook signatures - events come via WebSocket."""
        return True

    async def get_webhook_response(
        self, workflow_id: int, organization_id: int, workflow_run_id: int
    ) -> str:
        """ARI does not use webhook responses - call control is via REST API."""
        logger.warning(
            "get_webhook_response called for ARI - this should not happen. "
            "ARI uses REST API for call control, not webhooks."
        )
        return ""

    async def get_call_cost(self, call_id: str) -> Dict[str, Any]:
        """ARI/Asterisk does not provide call cost information."""
        return {
            "cost_usd": 0.0,
            "duration": 0,
            "status": "unknown",
            "error": "ARI does not support cost retrieval",
        }

    def parse_status_callback(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Parse ARI event data into generic status callback format.

        ARI events come from the WebSocket listener, not HTTP callbacks.
        """
        # Map ARI channel states to common status format
        state_map = {
            "Up": TelephonyCallStatus.ANSWERED,
            "Down": TelephonyCallStatus.COMPLETED,
            "Ringing": TelephonyCallStatus.RINGING,
            "Ring": TelephonyCallStatus.RINGING,
            "Busy": TelephonyCallStatus.BUSY,
            "Unavailable": TelephonyCallStatus.FAILED,
        }

        channel_state = data.get("channel", {}).get("state", "")
        event_type = data.get("type", "")

        # Determine status from event type
        if event_type == "StasisStart":
            status = TelephonyCallStatus.ANSWERED
        elif event_type == "StasisEnd":
            status = TelephonyCallStatus.COMPLETED
        elif event_type == "ChannelDestroyed":
            status = TelephonyCallStatus.COMPLETED
        else:
            status = state_map.get(channel_state, channel_state.lower())

        channel = data.get("channel", {})
        return {
            "call_id": channel.get("id", ""),
            "status": status,
            "from_number": channel.get("caller", {}).get("number"),
            "to_number": channel.get("dialplan", {}).get("exten"),
            "direction": None,
            "duration": None,
            "extra": data,
        }

    async def _wait_for_media(self, run_id, organization_id, run, timeout=5.0):
        """External media can connect before its StasisStart bridge task runs."""
        started = asyncio.get_running_loop().time()
        initial = run.gathered_context or {}
        caller = initial.get("call_id")
        external = initial.get("ext_channel_id")
        if not caller or not external:
            raise RuntimeError("ARI media missing caller or external channel")
        async with (
            asyncio.timeout(timeout),
            aiohttp.ClientSession(auth=self._get_auth()) as session,
        ):
            while run:
                ctx = run.gathered_context or {}
                if (
                    ctx.get("call_id") != caller
                    or ctx.get("ext_channel_id") != external
                ):
                    raise RuntimeError("ARI media channel changed during startup")
                bridge = ctx.get("bridge_id")
                if bridge:
                    async with session.get(
                        f"{self.base_url}/bridges/{bridge}"
                    ) as response:
                        response.raise_for_status()
                        members = (await response.json()).get("channels") or []
                    if caller in members and external in members:
                        async with session.get(
                            f"{self.base_url}/channels/{caller}"
                        ) as response:
                            response.raise_for_status()
                            if (await response.json()).get("state") == "Up":
                                elapsed = asyncio.get_running_loop().time() - started
                                logger.info(
                                    f"ARI media ready run={run_id} wait_ms={elapsed * 1000:.0f}"
                                )
                                return caller
                await asyncio.sleep(0.1)
                if not bridge:
                    run = await db_client.get_workflow_run(
                        run_id, organization_id=organization_id
                    )
        raise RuntimeError("ARI run disappeared during startup")

    async def handle_websocket(
        self,
        websocket: "WebSocket",
        workflow_id: int,
        organization_id: int,
        workflow_run_id: int,
    ) -> None:
        """
        Handle WebSocket connection from ARI externalMedia channel.

        Unlike Twilio (which sends "connected" and "start" JSON messages),
        Asterisk chan_websocket starts streaming audio immediately.
        """
        from api.services.pipecat.run_pipeline import run_pipeline_telephony

        # Get channel_id from workflow run context
        workflow_run = await db_client.get_workflow_run(
            workflow_run_id, organization_id=organization_id
        )
        if not workflow_run:
            raise RuntimeError("ARI run unavailable")
        try:
            channel_id = await self._wait_for_media(
                workflow_run_id, organization_id, workflow_run
            )
        except (TimeoutError, RuntimeError, aiohttp.ClientError) as exc:
            logger.error(
                f"ARI media unavailable run={workflow_run_id} cause={type(exc).__name__}"
            )
            await websocket.close(code=1011, reason="ARI media unavailable")
            return

        logger.info(
            f"[ARI] Starting pipeline for workflow_run {workflow_run_id}, channel={channel_id}"
        )

        await run_pipeline_telephony(
            websocket,
            provider_name=self.PROVIDER_NAME,
            workflow_id=workflow_id,
            workflow_run_id=workflow_run_id,
            organization_id=organization_id,
            call_id=channel_id,
            transport_kwargs={"channel_id": channel_id},
        )

    # ======== INBOUND CALL METHODS ========

    @classmethod
    def can_handle_webhook(
        cls, webhook_data: Dict[str, Any], headers: Dict[str, str]
    ) -> bool:
        """
        ARI does not use HTTP webhooks for inbound calls.
        Inbound calls are received via the ARI WebSocket event listener.
        """
        return False

    @staticmethod
    def parse_inbound_webhook(webhook_data: Dict[str, Any]) -> NormalizedInboundData:
        """Parse ARI event data into normalized inbound format."""
        channel = webhook_data.get("channel", {})
        caller = channel.get("caller", {})

        return NormalizedInboundData(
            provider=ARIProvider.PROVIDER_NAME,
            call_id=channel.get("id", ""),
            from_number=caller.get("number", ""),
            to_number=channel.get("dialplan", {}).get("exten", ""),
            direction="inbound",
            call_status=channel.get("state", ""),
            account_id=None,
            raw_data=webhook_data,
        )

    @staticmethod
    def validate_account_id(config_data: dict, webhook_account_id: str) -> bool:
        """ARI doesn't use account IDs for validation."""
        return True

    async def verify_inbound_signature(
        self,
        url: str,
        webhook_data: Dict[str, Any],
        headers: Dict[str, str],
        body: str = "",
    ) -> bool:
        """ARI authenticates via WebSocket connection credentials, not signatures."""
        return True

    async def start_inbound_stream(
        self,
        *,
        websocket_url: str,
        workflow_run_id: int,
        normalized_data,
        backend_endpoint: str,
    ):
        """ARI does not generate HTTP responses for inbound calls."""
        from fastapi import Response

        return Response(content="", status_code=204)

    @staticmethod
    def generate_error_response(error_type: str, message: str) -> tuple:
        """Generate a generic JSON error response."""
        from fastapi import Response

        return Response(
            content=json.dumps({"error": error_type, "message": message}),
            media_type="application/json",
        )

    @staticmethod
    def generate_validation_error_response(error_type) -> tuple:
        """Generate JSON error response for validation failures."""
        from fastapi import Response

        from api.errors.telephony_errors import TELEPHONY_ERROR_MESSAGES, TelephonyError

        message = TELEPHONY_ERROR_MESSAGES.get(
            error_type, TELEPHONY_ERROR_MESSAGES[TelephonyError.GENERAL_AUTH_FAILED]
        )

        return Response(
            content=json.dumps({"error": str(error_type), "message": message}),
            media_type="application/json",
        )

    # ======== CALL TRANSFER METHODS ========

    def supports_transfers(self) -> bool:
        """ARI supports call transfers via bridge manipulation."""
        return True

    async def transfer_external_pbx_call(
        self,
        *,
        identity: Dict[str, Any],
        destination: str,
        field_updates: Optional[Dict[str, str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Delegate a PBX-owned customer leg to the configured adapter."""

        adapter = self.external_pbx_adapter
        if adapter is None or not identity:
            return None
        identity_type = identity.get("type") or identity.get("provider")
        if identity_type != adapter.type:
            logger.warning(
                "[ARI External PBX] Captured identity does not match configured "
                f"adapter: identity={identity_type!r} adapter={adapter.type!r}"
            )
            return {
                "status": "failed",
                "action": "external_pbx_transfer",
                "message": "The external PBX call identity is invalid.",
                "reason": "external_pbx_identity_mismatch",
            }

        update_result = None
        if field_updates:
            update_result = await adapter.update_fields(identity, field_updates)
            if not update_result.ok:
                logger.warning(
                    "[ARI External PBX] Field update failed; continuing transfer "
                    f"adapter={adapter.type} message={update_result.message}"
                )

        transfer_result = await adapter.transfer(identity, destination)
        return {
            "status": "success" if transfer_result.ok else "failed",
            "action": "external_pbx_transfer",
            "message": (
                "Transferring your call now."
                if transfer_result.ok
                else "I'm sorry, I couldn't complete the transfer."
            ),
            "reason": None if transfer_result.ok else "external_pbx_transfer_failed",
            "field_update_ok": update_result.ok if update_result else None,
        }

    async def transfer_call(
        self,
        destination: str,
        transfer_id: str,
        conference_name: str,
        timeout: int = 30,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Initiate ARI call transfer by creating an outbound channel to the destination.

        This method creates the destination channel and returns immediately. The transfer
        process completes asynchronously - success/failure is determined by ARI events
        and communicated through the transfer event system.

              Args:
                  destination: Destination phone number (SIP endpoint)
                  transfer_id: Unique identifier for this transfer attempt
                  conference_name: Conference name (unused in ARI, kept for interface compatibility)
                  timeout: Transfer timeout in seconds
                  **kwargs: Additional arguments

              Returns:
                  Dict containing:
                      - call_sid: Destination channel ID
                      - status: "initiated"
                      - provider: "ari"
                      - raw_response: Full ARI channel creation response
        """
        if not self.validate_config():
            raise ValueError("ARI provider not properly configured")

        logger.info(
            f"[ARI Transfer] Initiating transfer {transfer_id} to {destination} "
            f"(timeout: {timeout}s)"
        )

        from api.services.telephony.call_transfer_manager import (
            get_call_transfer_manager,
        )

        # Get call transfer manager for event correlation mapping
        call_transfer_manager = await get_call_transfer_manager()

        sip_endpoint = transfer_endpoint(destination)

        # Build transfer appArgs for event correlation
        app_args = f"transfer,{transfer_id}"

        try:
            endpoint = f"{self.base_url}/channels"
            # Present a valid caller ID on the transfer leg. Without one the channel
            # goes out anonymous ("restricted") and the carrier/endpoint rejects it as
            # USER_BUSY. Prefer a caller_id supplied by the caller (e.g. the prospect's
            # number); otherwise fall back to an owned DID from
            # ARI_TRANSFER_DEFAULT_CALLER_ID.
            transfer_caller_id = (
                kwargs.get("caller_id")
                or os.environ.get("ARI_TRANSFER_DEFAULT_CALLER_ID", "").strip()
            )
            params = {
                "endpoint": sip_endpoint,
                "app": self.app_name,
                "appArgs": app_args,
                "timeout": timeout,  # Keep timeout for transfer calls
            }
            if transfer_caller_id:
                params["callerId"] = transfer_caller_id

            async with aiohttp.ClientSession() as session:
                async with session.post(
                    endpoint,
                    params=params,
                    auth=self._get_auth(),
                ) as response:
                    response_text = await response.text()

                    if response.status != 200:
                        error_msg = f"ARI channel creation failed: {response.status} {response_text}"
                        logger.error(f"[ARI Transfer] {error_msg}")
                        await call_transfer_manager.remove_transfer_context(transfer_id)
                        raise Exception(error_msg)

                    result = json.loads(response_text)

            destination_channel_id = result.get("id", "")
            if not destination_channel_id:
                logger.error(
                    f"[ARI Transfer] Failed to get channel ID from response: {result}"
                )
                await call_transfer_manager.remove_transfer_context(transfer_id)
                raise Exception("Failed to create destination channel")

            # Store transfer channel mapping for event correlation
            await call_transfer_manager.store_transfer_channel_mapping(
                destination_channel_id, transfer_id
            )

            logger.info(
                f"[ARI Transfer] Originated destination channel {destination_channel_id} "
                f"for transfer {transfer_id}"
            )

            return {
                "call_sid": destination_channel_id,
                "status": "initiated",
                "provider": self.PROVIDER_NAME,
                "raw_response": result,
            }

        except Exception as e:
            logger.error(
                f"[ARI Transfer] Failed to originate call transfer destination channel: {e}"
            )
            await call_transfer_manager.remove_transfer_context(transfer_id)
            raise

    # ======== ARI-SPECIFIC METHODS ========

    async def hangup_channel(self, channel_id: str, reason: str = "normal") -> bool:
        """Hang up an ARI channel."""
        endpoint = f"{self.base_url}/channels/{channel_id}"
        params = {"reason_code": reason}

        try:
            async with aiohttp.ClientSession() as session:
                async with session.delete(
                    endpoint, params=params, auth=self._get_auth()
                ) as response:
                    if response.status in (200, 204):
                        logger.info(f"[ARI] Channel {channel_id} hung up")
                        return True
                    else:
                        error = await response.text()
                        logger.error(
                            f"[ARI] Failed to hangup channel {channel_id}: {error}"
                        )
                        return False
        except Exception as e:
            logger.error(f"[ARI] Exception hanging up channel {channel_id}: {e}")
            return False

    async def answer_channel(self, channel_id: str) -> bool:
        """Answer an ARI channel."""
        endpoint = f"{self.base_url}/channels/{channel_id}/answer"

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(endpoint, auth=self._get_auth()) as response:
                    if response.status in (200, 204):
                        logger.info(f"[ARI] Channel {channel_id} answered")
                        return True
                    else:
                        error = await response.text()
                        logger.error(
                            f"[ARI] Failed to answer channel {channel_id}: {error}"
                        )
                        return False
        except Exception as e:
            logger.error(f"[ARI] Exception answering channel {channel_id}: {e}")
            return False

    def get_ws_url(self) -> str:
        """Get the ARI WebSocket URL for event listening."""
        parsed = urlparse(self.ari_endpoint)
        ws_scheme = "wss" if parsed.scheme == "https" else "ws"
        return (
            f"{ws_scheme}://{parsed.netloc}/ari/events"
            f"?api_key={self.app_name}:{self.app_password}"
            f"&app={self.app_name}"
            f"&subscribeAll=true"
        )
