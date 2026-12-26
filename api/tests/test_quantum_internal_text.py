from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from api.routes import workflow_text_chat as chat


def test_internal_text_requires_exact_service_authority(monkeypatch):
    monkeypatch.setenv("QUANTUM_INTERNAL_WORKFLOW_ID", "42")
    monkeypatch.setenv("QUANTUM_INTERNAL_ORGANIZATION_ID", "5")
    monkeypatch.setenv("QUANTUM_DOGRAH_GATEWAY_SECRET", "x" * 40)
    user = SimpleNamespace(selected_organization_id=5)
    request = SimpleNamespace(
        headers={"x-api-key": "key", "x-quantum-service": "x" * 40}
    )
    chat._assert_quantum_text_caller(request, 42, user)
    for invalid_request, workflow, actor in [
        (SimpleNamespace(headers={"x-api-key": "key"}), 42, user),
        (SimpleNamespace(headers={"x-quantum-service": "x" * 40}), 42, user),
        (request, 43, user),
        (request, 42, SimpleNamespace(selected_organization_id=6)),
    ]:
        with pytest.raises(HTTPException) as exc:
            chat._assert_quantum_text_caller(invalid_request, workflow, actor)
        assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_internal_text_requires_current_bound_delegation(monkeypatch):
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    session_id = str(uuid4())
    run = SimpleNamespace(
        id=11,
        initial_context={
            "quantum_internal_session": True,
            "quantum_internal_text": True,
            "quantum_session_id": session_id,
            "quantum_text_expires_at": (
                datetime.now(UTC) + timedelta(minutes=5)
            ).isoformat(),
        },
    )
    user = SimpleNamespace(selected_organization_id=5)
    gateway = AsyncMock(
        return_value={"status": "ok", "data": {"active": True, "sessionId": session_id}}
    )
    monkeypatch.setattr(chat, "gateway_request", gateway)
    await chat._require_quantum_text_delegation(run, user)
    gateway.assert_awaited_once_with(session_id, 5, 11, "session_check", {})
    gateway.return_value = {
        "status": "ok",
        "data": {"active": True, "sessionId": str(uuid4())},
    }
    with pytest.raises(HTTPException):
        await chat._require_quantum_text_delegation(run, user)
    run.initial_context["quantum_text_expires_at"] = (
        datetime.now(UTC) - timedelta(seconds=1)
    ).isoformat()
    with pytest.raises(HTTPException):
        await chat._require_quantum_text_delegation(run, user)
