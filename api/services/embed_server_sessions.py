"""Server-bound embed sessions: a website's own server starts the call.

The public embed flow (``POST /public/embed/init``) lets the browser pass
``context_variables`` straight into the run's ``initial_context``. That is fine
for cosmetic context, but it means anything a tool trusts from
``initial_context`` (a commerce session id/token, a tenant, a customer) can be
set by whoever opens the page's developer tools.

A server-bound session closes that gap without a second WebRTC path:

1. The website's **server** (which has already authenticated its visitor)
   calls ``POST /api/v1/workflow/{workflow_id}/embed-sessions`` with an API key
   of the workflow's organization and the trusted ``initial_context``.
2. Dograh creates the workflow run and an ordinary embed session for the
   workflow's active embed token, and returns the session token.
3. The browser hands that session token to the widget
   (``DograhWidget.start({ sessionToken })``), which skips ``/init`` and uses
   the existing TURN and signaling endpoints, still under the token's domain
   allowlist.

An embed token whose settings carry ``serverSessionsOnly: true`` refuses the
anonymous ``/init`` path altogether, and its sessions are single use: once a
run has started, the signaling endpoint will not start it again.
"""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Optional
from uuid import UUID

from api.db import db_client
from api.enums import WorkflowRunMode, WorkflowRunState
from api.services.workflow.run_creation import prepare_workflow_run_inputs

#: Embed token setting: only server-bound sessions may start this agent.
SERVER_SESSIONS_ONLY = "serverSessionsOnly"
#: Marker written into initial_context of a server-bound run.
SERVER_BOUND_MARKER = "embed_server_bound"
QUANTUM_INTERNAL_MARKER = "quantum_internal_session"
QUANTUM_CLAIM_MARKER = "quantum_connection_claimed"
QUANTUM_CONNECT_BY = "quantum_connect_by"


def configured_quantum_workflow(workflow_id: int) -> bool:
    return str(workflow_id) == os.environ.get("QUANTUM_INTERNAL_WORKFLOW_ID")


def is_quantum_token(embed_token: Any) -> bool:
    settings = getattr(embed_token, "settings", None) or {}
    return settings.get("quantumInternal") is True or configured_quantum_workflow(
        getattr(embed_token, "workflow_id", 0)
    )


MIN_TTL_SECONDS = 30
MAX_TTL_SECONDS = 900
DEFAULT_TTL_SECONDS = 300
MAX_CONTEXT_BYTES = 16_384


class EmbedSessionError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass
class ServerBoundSession:
    session_token: str
    workflow_run_id: int
    workflow_id: int
    expires_at: datetime


def requires_server_sessions(embed_token: Any) -> bool:
    settings = getattr(embed_token, "settings", None) or {}
    return bool(settings.get(SERVER_SESSIONS_ONLY)) or is_quantum_token(embed_token)


def session_already_used(embed_token: Any, workflow_run: Any) -> bool:
    """A server-bound token's run may be connected once, never restarted."""
    if not requires_server_sessions(embed_token):
        return False
    if getattr(workflow_run, "is_completed", False):
        return True
    state = getattr(workflow_run, "state", None)
    return state not in (None, WorkflowRunState.INITIALIZED.value)


def generate_session_token() -> str:
    return f"emb_session_{secrets.token_urlsafe(32)}"


def _validate_context(initial_context: Optional[dict]) -> dict:
    context = dict(initial_context or {})
    if len(json.dumps(context, default=str)) > MAX_CONTEXT_BYTES:
        raise EmbedSessionError("initial_context is too large", 413)
    for reserved in (
        "provider",
        SERVER_BOUND_MARKER,
        QUANTUM_INTERNAL_MARKER,
        QUANTUM_CLAIM_MARKER,
        QUANTUM_CONNECT_BY,
    ):
        context.pop(reserved, None)
    return context


async def create_server_bound_session(
    *,
    workflow_id: int,
    organization_id: int,
    initial_context: Optional[dict],
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    require_quantum_internal: bool = False,
    client_ip: Optional[str] = None,
    user_agent: Optional[str] = None,
    origin: Optional[str] = None,
) -> ServerBoundSession:
    """Create a run + embed session for ``workflow_id`` in ``organization_id``.

    The workflow and its embed token are looked up with the caller's
    organization, so an API key can only start its own organization's agents.
    """
    if not MIN_TTL_SECONDS <= ttl_seconds <= MAX_TTL_SECONDS:
        raise EmbedSessionError(
            f"ttl_seconds must be between {MIN_TTL_SECONDS} and {MAX_TTL_SECONDS}"
        )
    context = _validate_context(initial_context)

    workflow = await db_client.get_workflow(
        workflow_id, organization_id=organization_id
    )
    if not workflow:
        raise EmbedSessionError(f"Workflow {workflow_id} not found", 404)

    tokens = await db_client.get_embed_tokens_by_workflow(
        workflow_id, organization_id, active_only=True
    )
    embed_token = tokens[0] if tokens else None
    if embed_token is None:
        raise EmbedSessionError("This workflow has no active embed token", 409)
    dedicated = any(
        is_quantum_token(token) for token in tokens
    ) or configured_quantum_workflow(workflow_id)
    if dedicated and not require_quantum_internal:
        raise EmbedSessionError(
            "Dedicated internal workflow requires internal session", 403
        )
    if require_quantum_internal:
        settings = embed_token.settings or {}
        if (
            not configured_quantum_workflow(workflow_id)
            or str(organization_id)
            != os.environ.get("QUANTUM_INTERNAL_ORGANIZATION_ID")
            or origin != os.environ.get("QUANTUM_INTERNAL_BROWSER_ORIGIN")
            or settings.get(SERVER_SESSIONS_ONLY) is not True
            or settings.get("quantumInternal") is not True
            or not embed_token.allowed_domains
            or not origin
        ):
            raise EmbedSessionError(
                "Dedicated internal server-only workflow required", 403
            )
        from api.routes.public_embed import validate_origin

        if not validate_origin(origin, embed_token.allowed_domains):
            raise EmbedSessionError("Internal session origin not allowed", 403)
        try:
            if set(context) != {"quantum_session_id"}:
                raise ValueError("unexpected context")
            UUID(context["quantum_session_id"])
        except (ValueError, TypeError, AttributeError):
            raise EmbedSessionError("Invalid delegated session reference", 400)
    now = datetime.now(UTC)
    if embed_token.expires_at and embed_token.expires_at < now:
        raise EmbedSessionError("Embed token has expired", 403)
    if embed_token.usage_limit and embed_token.usage_count >= embed_token.usage_limit:
        raise EmbedSessionError("Embed token usage limit exceeded", 429)

    run_inputs = await prepare_workflow_run_inputs(db_client, workflow)
    workflow_run = await db_client.create_workflow_run(
        name=f"Embed Run (server) - {now.isoformat()}",
        workflow_id=workflow_id,
        mode=WorkflowRunMode.SMALLWEBRTC.value,
        user_id=embed_token.created_by,
        organization_id=organization_id,
        initial_context={
            **context,
            "provider": WorkflowRunMode.SMALLWEBRTC.value,
            SERVER_BOUND_MARKER: True,
            **(
                {
                    QUANTUM_INTERNAL_MARKER: True,
                    QUANTUM_CONNECT_BY: (
                        now + timedelta(seconds=min(ttl_seconds, 120))
                    ).isoformat(),
                }
                if require_quantum_internal
                else {}
            ),
        },
        definition_id=run_inputs.definition_id,
    )

    session_token = generate_session_token()
    expires_at = now + timedelta(seconds=ttl_seconds)
    await db_client.create_embed_session(
        session_token=session_token,
        embed_token_id=embed_token.id,
        workflow_run_id=workflow_run.id,
        client_ip=(client_ip or None) and client_ip[:45],
        user_agent=(user_agent or "")[:500] or None,
        origin=(origin or "")[:255] or None,
        expires_at=expires_at,
    )
    await db_client.increment_embed_token_usage(embed_token.id)
    return ServerBoundSession(
        session_token=session_token,
        workflow_run_id=workflow_run.id,
        workflow_id=workflow_id,
        expires_at=expires_at,
    )
