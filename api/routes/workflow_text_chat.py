import hmac
import os
from datetime import UTC, datetime, timedelta
from typing import Any, Dict
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pipecat.utils.run_context import set_current_run_id
from pydantic import BaseModel, ConfigDict, Field

from api.db import db_client
from api.db.models import UserModel, WorkflowRunTextSessionModel
from api.enums import WorkflowRunMode
from api.services.auth.depends import get_user_with_selected_organization
from api.services.embed_server_sessions import (
    QUANTUM_INTERNAL_MARKER,
    SERVER_BOUND_MARKER,
    configured_quantum_workflow,
)
from api.services.quota_service import authorize_workflow_run_start
from api.services.workflow.quantum_gateway_tools import gateway_request
from api.services.workflow.run_creation import prepare_workflow_run_inputs
from api.services.workflow.text_chat_session_service import (
    TextChatPendingTurnLostError,
    TextChatSessionExecutionError,
    TextChatSessionRevisionConflictError,
    TextChatTurnNotFoundError,
    append_text_chat_user_message,
    default_text_chat_checkpoint,
    default_text_chat_session_data,
    execute_pending_text_chat_turn,
    initialize_text_chat_session,
    normalize_text_chat_checkpoint,
    normalize_text_chat_session_data,
    rewind_text_chat_session_state,
)

router = APIRouter(prefix="/workflow", tags=["workflow-text-chat"])


class CreateTextChatSessionRequest(BaseModel):
    name: str | None = None
    initial_context: Dict[str, Any] | None = None
    annotations: Dict[str, Any] | None = None


class AppendTextChatMessageRequest(BaseModel):
    text: str = Field(min_length=1)
    expected_revision: int | None = None


class RewindTextChatSessionRequest(BaseModel):
    cursor_turn_id: str | None = None
    expected_revision: int | None = None


class WorkflowRunTextSessionResponse(BaseModel):
    workflow_run_id: int
    workflow_id: int
    name: str
    mode: str
    state: str
    is_completed: bool
    revision: int
    initial_context: Dict[str, Any] | None = None
    gathered_context: Dict[str, Any] | None = None
    annotations: Dict[str, Any] | None = None
    session_data: Dict[str, Any]
    checkpoint: Dict[str, Any]
    created_at: datetime
    updated_at: datetime | None = None


def _get_state_value(state: Any) -> str:
    return state.value if hasattr(state, "value") else str(state)


def _build_response(
    text_session: WorkflowRunTextSessionModel,
) -> WorkflowRunTextSessionResponse:
    workflow_run = text_session.workflow_run
    return WorkflowRunTextSessionResponse(
        workflow_run_id=workflow_run.id,
        workflow_id=workflow_run.workflow_id,
        name=workflow_run.name,
        mode=workflow_run.mode,
        state=_get_state_value(workflow_run.state),
        is_completed=workflow_run.is_completed,
        revision=text_session.revision,
        initial_context=workflow_run.initial_context,
        gathered_context=workflow_run.gathered_context,
        annotations=workflow_run.annotations,
        session_data=normalize_text_chat_session_data(text_session.session_data),
        checkpoint=normalize_text_chat_checkpoint(text_session.checkpoint),
        created_at=text_session.created_at,
        updated_at=text_session.updated_at,
    )


def _revision_conflict_detail(e: Any) -> dict[str, Any]:
    return {
        "message": "Text chat session revision conflict",
        "expected_revision": e.expected_revision,
        "actual_revision": e.actual_revision,
    }


async def _ensure_text_chat_quota(
    user: UserModel,
    workflow_id: int,
    workflow_run_id: int,
) -> None:
    quota_result = await authorize_workflow_run_start(
        workflow_id=workflow_id,
        organization_id=user.selected_organization_id,
        workflow_run_id=workflow_run_id,
        actor_user=user,
    )
    if not quota_result.has_quota:
        raise HTTPException(status_code=402, detail=quota_result.error_message)


async def _load_text_session_or_404(
    workflow_id: int,
    run_id: int,
    user: UserModel,
    *,
    internal: bool = False,
) -> WorkflowRunTextSessionModel:
    set_current_run_id(run_id)
    text_session = await db_client.get_workflow_run_text_session(
        run_id, organization_id=user.selected_organization_id
    )
    if not text_session or not text_session.workflow_run:
        raise HTTPException(status_code=404, detail="Text chat session not found")
    if text_session.workflow_run.workflow_id != workflow_id:
        raise HTTPException(status_code=404, detail="Text chat session not found")
    if text_session.workflow_run.mode != WorkflowRunMode.TEXTCHAT.value:
        raise HTTPException(
            status_code=400, detail="Workflow run is not a text chat session"
        )
    context = text_session.workflow_run.initial_context or {}
    if not internal and (
        configured_quantum_workflow(workflow_id)
        or context.get(QUANTUM_INTERNAL_MARKER) is True
    ):
        raise HTTPException(status_code=404, detail="Text chat session not found")
    return text_session


async def _execute_pending_turn_response(
    *,
    workflow_id: int,
    run_id: int,
    text_session: WorkflowRunTextSessionModel,
) -> WorkflowRunTextSessionResponse:
    try:
        updated_text_session = await execute_pending_text_chat_turn(
            workflow_id=workflow_id,
            run_id=run_id,
            text_session=text_session,
        )
    except TextChatSessionRevisionConflictError as e:
        raise HTTPException(status_code=409, detail=_revision_conflict_detail(e))
    except TextChatPendingTurnLostError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except TextChatSessionExecutionError as e:
        raise HTTPException(status_code=500, detail=str(e))

    return _build_response(updated_text_session)


@router.post(
    "/{workflow_id}/text-chat/sessions",
    response_model=WorkflowRunTextSessionResponse,
)
async def create_text_chat_session(
    workflow_id: int,
    request: CreateTextChatSessionRequest,
    user: UserModel = Depends(get_user_with_selected_organization),
) -> WorkflowRunTextSessionResponse:
    if (
        configured_quantum_workflow(workflow_id)
        or (request.initial_context or {}).get(QUANTUM_INTERNAL_MARKER) is True
    ):
        raise HTTPException(
            status_code=403, detail="Internal workflow requires delegated session"
        )
    session_name = request.name or f"WR-TEXT-{uuid4().hex[:6].upper()}"
    try:
        workflow = await db_client.get_workflow(
            workflow_id, organization_id=user.selected_organization_id
        )
        if not workflow:
            raise ValueError(f"Workflow with ID {workflow_id} not found")
        run_inputs = await prepare_workflow_run_inputs(
            db_client,
            workflow,
            initial_context=request.initial_context,
            use_draft=True,
            include_template_context=True,
        )
        workflow_run = await db_client.create_workflow_run(
            name=session_name,
            workflow_id=workflow_id,
            mode=WorkflowRunMode.TEXTCHAT.value,
            user_id=user.id,
            initial_context=run_inputs.initial_context,
            organization_id=user.selected_organization_id,
            definition_id=run_inputs.definition_id,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))

    set_current_run_id(workflow_run.id)
    await _ensure_text_chat_quota(user, workflow_id, workflow_run.id)

    annotations = {
        "tester": {
            "source": "workflow_editor",
            "modality": "text",
        }
    }
    if request.annotations:
        annotations = {**annotations, **request.annotations}
    workflow_run = await db_client.update_workflow_run(
        workflow_run.id,
        annotations=annotations,
    )

    text_session = await db_client.ensure_workflow_run_text_session(
        workflow_run.id,
        session_data=default_text_chat_session_data(),
        checkpoint=default_text_chat_checkpoint(),
    )

    try:
        text_session = await initialize_text_chat_session(
            run_id=workflow_run.id,
            text_session=text_session,
        )
    except TextChatSessionRevisionConflictError as e:
        raise HTTPException(status_code=409, detail=_revision_conflict_detail(e))

    return await _execute_pending_turn_response(
        workflow_id=workflow_id,
        run_id=workflow_run.id,
        text_session=text_session,
    )


@router.get(
    "/{workflow_id}/text-chat/sessions/{run_id}",
    response_model=WorkflowRunTextSessionResponse,
)
async def get_text_chat_session(
    workflow_id: int,
    run_id: int,
    user: UserModel = Depends(get_user_with_selected_organization),
) -> WorkflowRunTextSessionResponse:
    text_session = await _load_text_session_or_404(workflow_id, run_id, user)
    return _build_response(text_session)


@router.post(
    "/{workflow_id}/text-chat/sessions/{run_id}/messages",
    response_model=WorkflowRunTextSessionResponse,
)
async def append_text_chat_message(
    workflow_id: int,
    run_id: int,
    request: AppendTextChatMessageRequest,
    user: UserModel = Depends(get_user_with_selected_organization),
) -> WorkflowRunTextSessionResponse:
    text_session = await _load_text_session_or_404(workflow_id, run_id, user)
    await _ensure_text_chat_quota(user, workflow_id, run_id)

    try:
        text_session = await append_text_chat_user_message(
            run_id=run_id,
            text_session=text_session,
            user_text=request.text,
            expected_revision=request.expected_revision,
        )
    except TextChatSessionRevisionConflictError as e:
        raise HTTPException(status_code=409, detail=_revision_conflict_detail(e))

    return await _execute_pending_turn_response(
        workflow_id=workflow_id,
        run_id=run_id,
        text_session=text_session,
    )


@router.post(
    "/{workflow_id}/text-chat/sessions/{run_id}/rewind",
    response_model=WorkflowRunTextSessionResponse,
)
async def rewind_text_chat_session(
    workflow_id: int,
    run_id: int,
    request: RewindTextChatSessionRequest,
    user: UserModel = Depends(get_user_with_selected_organization),
) -> WorkflowRunTextSessionResponse:
    text_session = await _load_text_session_or_404(workflow_id, run_id, user)
    try:
        text_session = await rewind_text_chat_session_state(
            run_id=run_id,
            text_session=text_session,
            cursor_turn_id=request.cursor_turn_id,
            expected_revision=request.expected_revision,
        )
    except TextChatTurnNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except TextChatSessionRevisionConflictError as e:
        raise HTTPException(status_code=409, detail=_revision_conflict_detail(e))

    return _build_response(text_session)


# Quantum's internal text transport reuses the pinned Pipecat text runner and
# its persisted checkpoints. No browser credentials or client-defined tools.
_QUANTUM_TEXT_MARKER = "quantum_internal_text"
_QUANTUM_TEXT_EXPIRY = "quantum_text_expires_at"


class QuantumTextReserveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: UUID
    origin: str = Field(min_length=1, max_length=255)


class QuantumTextMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=800)
    expected_revision: int = Field(ge=0)


def _assert_quantum_text_caller(
    request: Request, workflow_id: int, user: UserModel
) -> None:
    secret = os.environ.get("QUANTUM_DOGRAH_GATEWAY_SECRET", "")
    supplied = request.headers.get("x-quantum-service", "")
    if (
        not request.headers.get("x-api-key")
        or len(secret) < 32
        or not hmac.compare_digest(secret.encode(), supplied.encode())
        or not configured_quantum_workflow(workflow_id)
        or str(user.selected_organization_id)
        != os.environ.get("QUANTUM_INTERNAL_ORGANIZATION_ID")
    ):
        raise HTTPException(status_code=403, detail="Internal text session unavailable")


async def _require_quantum_text_delegation(run, user: UserModel) -> None:
    context = run.initial_context or {}
    if (
        context.get(QUANTUM_INTERNAL_MARKER) is not True
        or context.get(_QUANTUM_TEXT_MARKER) is not True
    ):
        raise HTTPException(status_code=403, detail="Internal text session unavailable")
    try:
        session_id = str(UUID(context["quantum_session_id"]))
        expiry = datetime.fromisoformat(context[_QUANTUM_TEXT_EXPIRY])
        if expiry <= datetime.now(UTC):
            raise ValueError("expired")
    except (ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(status_code=403, detail="Internal text session unavailable")
    result = await gateway_request(
        session_id, user.selected_organization_id, run.id, "session_check", {}
    )
    data = result.get("data") or {}
    if (
        result.get("status") != "ok"
        or data.get("active") is not True
        or data.get("sessionId") != session_id
    ):
        raise HTTPException(status_code=403, detail="Internal text authorization ended")


@router.post("/{workflow_id}/quantum-text/sessions")
async def reserve_quantum_text_session(
    workflow_id: int,
    body: QuantumTextReserveRequest,
    request: Request,
    user: UserModel = Depends(get_user_with_selected_organization),
):
    _assert_quantum_text_caller(request, workflow_id, user)
    if body.origin != os.environ.get("QUANTUM_INTERNAL_BROWSER_ORIGIN"):
        raise HTTPException(status_code=403, detail="Internal text origin unavailable")
    workflow = await db_client.get_workflow(
        workflow_id, organization_id=user.selected_organization_id
    )
    if not workflow:
        raise HTTPException(status_code=404, detail="Internal workflow unavailable")
    tokens = await db_client.get_embed_tokens_by_workflow(
        workflow_id, user.selected_organization_id, active_only=True
    )
    token = tokens[0] if tokens else None
    settings = (token.settings or {}) if token else {}
    from api.routes.public_embed import validate_origin

    if (
        not token
        or settings.get("serverSessionsOnly") is not True
        or settings.get("quantumInternal") is not True
        or not token.allowed_domains
        or not validate_origin(body.origin, token.allowed_domains)
        or (token.expires_at and token.expires_at <= datetime.now(UTC))
    ):
        raise HTTPException(
            status_code=403, detail="Dedicated internal workflow required"
        )
    run_inputs = await prepare_workflow_run_inputs(db_client, workflow)
    expiry = datetime.now(UTC) + timedelta(seconds=600)
    run = await db_client.create_workflow_run(
        name="Quantum OS internal text",
        workflow_id=workflow_id,
        mode=WorkflowRunMode.TEXTCHAT.value,
        user_id=user.id,
        organization_id=user.selected_organization_id,
        definition_id=run_inputs.definition_id,
        initial_context={
            QUANTUM_INTERNAL_MARKER: True,
            SERVER_BOUND_MARKER: True,
            _QUANTUM_TEXT_MARKER: True,
            _QUANTUM_TEXT_EXPIRY: expiry.isoformat(),
            "quantum_session_id": str(body.session_id),
            "provider": WorkflowRunMode.TEXTCHAT.value,
        },
    )
    set_current_run_id(run.id)
    await _ensure_text_chat_quota(user, workflow_id, run.id)
    session = await db_client.ensure_workflow_run_text_session(
        run.id,
        session_data=default_text_chat_session_data(),
        checkpoint=default_text_chat_checkpoint(),
    )
    # No LLM turn until NetEnroll has bound the exact run to its Redis delegation.
    return {
        "run_id": run.id,
        "workflow_id": workflow_id,
        "organization_id": user.selected_organization_id,
        "revision": session.revision,
        "expires_at": expiry.isoformat(),
    }


@router.post("/{workflow_id}/quantum-text/sessions/{run_id}/messages")
async def append_quantum_text_message(
    workflow_id: int,
    run_id: int,
    body: QuantumTextMessageRequest,
    request: Request,
    user: UserModel = Depends(get_user_with_selected_organization),
):
    _assert_quantum_text_caller(request, workflow_id, user)
    session = await _load_text_session_or_404(workflow_id, run_id, user, internal=True)
    await _require_quantum_text_delegation(session.workflow_run, user)
    if session.workflow_run.is_completed or not body.text.strip():
        raise HTTPException(
            status_code=409, detail="Conversation ended or message empty"
        )
    state = normalize_text_chat_session_data(session.session_data)
    if state.get("status") != "idle" or session.revision != body.expected_revision:
        raise HTTPException(
            status_code=409, detail="Conversation turn is pending or changed"
        )
    await _ensure_text_chat_quota(user, workflow_id, run_id)
    try:
        session = await append_text_chat_user_message(
            run_id=run_id,
            text_session=session,
            user_text=body.text.strip(),
            expected_revision=body.expected_revision,
        )
        updated = await execute_pending_text_chat_turn(
            workflow_id=workflow_id, run_id=run_id, text_session=session
        )
    except TextChatSessionRevisionConflictError:
        raise HTTPException(status_code=409, detail="Conversation changed")
    except (TextChatSessionExecutionError, TextChatPendingTurnLostError):
        raise HTTPException(
            status_code=503,
            detail="Conversation turn unavailable; check the reviewed operations before retrying",
        )
    await _require_quantum_text_delegation(updated.workflow_run, user)
    turns = normalize_text_chat_session_data(updated.session_data)["turns"]
    assistant = (
        (turns[-1].get("assistant_message") or {}).get("text") if turns else None
    )
    return {
        "run_id": run_id,
        "revision": updated.revision,
        "assistant": assistant or "",
    }
