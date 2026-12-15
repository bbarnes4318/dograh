import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from api.enums import WorkflowRunState
from api.routes.webrtc_signaling import SignalingManager
from api.services.call_concurrency import CallConcurrencyLimitError


class _FakeWebSocket:
    def __init__(self):
        self.send_json = AsyncMock()


class _FakePeerConnection:
    def __init__(self):
        self.renegotiate = AsyncMock()

    def get_answer(self):
        return {"sdp": "v=0\r\n", "type": "answer", "pc_id": "pc-1"}


def _offer_payload(pc_id: str = "pc-1") -> dict:
    return {
        "pc_id": pc_id,
        "sdp": "v=0\r\n",
        "type": "offer",
    }


@pytest.mark.asyncio
async def test_public_embed_offer_rejects_when_org_concurrency_limit_reached():
    manager = SignalingManager()
    ws = _FakeWebSocket()
    user = SimpleNamespace(id=7)

    with (
        patch("api.routes.webrtc_signaling.db_client") as mock_db,
        patch(
            "api.routes.webrtc_signaling.authorize_workflow_run_start",
            new=AsyncMock(
                return_value=SimpleNamespace(has_quota=True, error_message="")
            ),
        ),
        patch("api.routes.webrtc_signaling.call_concurrency") as mock_concurrency,
    ):
        mock_db.get_workflow_organization_id = AsyncMock(return_value=11)
        mock_concurrency.acquire_org_slot = AsyncMock(
            side_effect=CallConcurrencyLimitError(
                organization_id=11,
                source="public_embed",
                wait_time=0,
                max_concurrent=2,
            )
        )
        mock_concurrency.bind_workflow_run = AsyncMock()

        await manager._handle_offer(
            ws,
            _offer_payload(),
            workflow_id=33,
            workflow_run_id=501,
            user=user,
            organization_id=11,
            connection_key="conn-1",
            enforce_call_concurrency=True,
            call_concurrency_source="public_embed",
        )

    ws.send_json.assert_awaited_once_with(
        {
            "type": "error",
            "payload": {
                "error_type": "concurrency_limit_exceeded",
                "message": "Concurrent call limit reached",
            },
        }
    )
    mock_concurrency.bind_workflow_run.assert_not_called()


@pytest.mark.asyncio
async def test_public_embed_renegotiation_does_not_acquire_another_slot():
    manager = SignalingManager()
    ws = _FakeWebSocket()
    user = SimpleNamespace(id=7)
    connection_key = "conn-1"
    pc = _FakePeerConnection()
    manager._peer_connections["pc-1"] = pc
    manager._peer_connection_owners["pc-1"] = connection_key

    with (
        patch("api.routes.webrtc_signaling.db_client") as mock_db,
        patch(
            "api.routes.webrtc_signaling.authorize_workflow_run_start",
            new=AsyncMock(
                return_value=SimpleNamespace(has_quota=True, error_message="")
            ),
        ),
        patch("api.routes.webrtc_signaling.call_concurrency") as mock_concurrency,
    ):
        mock_db.get_workflow_organization_id = AsyncMock(return_value=11)
        mock_concurrency.acquire_org_slot = AsyncMock()

        await manager._handle_offer(
            ws,
            _offer_payload(),
            workflow_id=33,
            workflow_run_id=501,
            user=user,
            organization_id=11,
            connection_key=connection_key,
            enforce_call_concurrency=True,
            call_concurrency_source="public_embed",
        )

    mock_concurrency.acquire_org_slot.assert_not_called()
    pc.renegotiate.assert_awaited_once()
    assert ws.send_json.await_args.args[0]["type"] == "answer"


@pytest.mark.asyncio
async def test_signaling_websocket_rejects_run_not_owned_by_workflow():
    """The URL workflow_id drives org/quota/concurrency accounting, so a
    workflow_id that doesn't own the run must be rejected before signaling."""
    from fastapi import HTTPException

    from api.routes.webrtc_signaling import signaling_websocket

    ws = _FakeWebSocket()
    user = SimpleNamespace(id=7, selected_organization_id=11)

    with (
        patch("api.routes.webrtc_signaling.db_client") as mock_db,
        patch("api.routes.webrtc_signaling.signaling_manager") as mock_manager,
    ):
        mock_db.get_workflow_run = AsyncMock(
            return_value=SimpleNamespace(id=501, workflow_id=99)
        )
        mock_manager.handle_websocket = AsyncMock()

        with pytest.raises(HTTPException) as exc_info:
            await signaling_websocket(
                ws, workflow_id=33, workflow_run_id=501, user=user
            )

    assert exc_info.value.status_code == 400
    mock_manager.handle_websocket.assert_not_called()


@pytest.mark.asyncio
async def test_signaling_websocket_accepts_matching_workflow_and_run(monkeypatch):
    from api.routes.webrtc_signaling import signaling_websocket

    monkeypatch.delenv("QUANTUM_INTERNAL_WORKFLOW_ID", raising=False)
    ws = _FakeWebSocket()
    user = SimpleNamespace(id=7, selected_organization_id=11)

    with (
        patch("api.routes.webrtc_signaling.db_client") as mock_db,
        patch("api.routes.webrtc_signaling.signaling_manager") as mock_manager,
    ):
        mock_db.get_workflow_run = AsyncMock(
            return_value=SimpleNamespace(id=501, workflow_id=33, initial_context={})
        )
        mock_manager.handle_websocket = AsyncMock()

        await signaling_websocket(ws, workflow_id=33, workflow_run_id=501, user=user)

    mock_manager.handle_websocket.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "configured, context", [(True, {}), (False, {"quantum_internal_session": True})]
)
async def test_signaling_websocket_rejects_internal_quantum_run(
    monkeypatch, configured, context
):
    from api.routes.webrtc_signaling import signaling_websocket

    monkeypatch.setenv("QUANTUM_INTERNAL_WORKFLOW_ID", "33" if configured else "99")
    ws = _FakeWebSocket()
    ws.close = AsyncMock()
    user = SimpleNamespace(id=7, selected_organization_id=11)
    with (
        patch("api.routes.webrtc_signaling.db_client") as mock_db,
        patch("api.routes.webrtc_signaling.signaling_manager") as mock_manager,
    ):
        mock_db.get_workflow_run = AsyncMock(
            return_value=SimpleNamespace(
                id=501, workflow_id=33, initial_context=context
            )
        )
        mock_manager.handle_websocket = AsyncMock()
        await signaling_websocket(ws, workflow_id=33, workflow_run_id=501, user=user)

    ws.close.assert_awaited_once()
    assert ws.close.await_args.kwargs["code"] == 1008
    mock_manager.handle_websocket.assert_not_called()


class _ConnectedWebSocket:
    def __init__(self):
        from starlette.websockets import WebSocketState

        self.application_state = WebSocketState.CONNECTED
        self.send_json = AsyncMock()
        self.close = AsyncMock()


class _FakeNewPeerConnection:
    """Stands in for SmallWebRTCConnection on the new-offer path."""

    instances: list = []

    def __init__(self, *args, **kwargs):
        self.pc_id = None
        self.initialize = AsyncMock()
        self.disconnect = AsyncMock()
        self.handlers = {}
        _FakeNewPeerConnection.instances.append(self)

    def event_handler(self, name):
        def decorator(fn):
            self.handlers[name] = fn
            return fn

        return decorator

    def get_answer(self):
        return {"sdp": "v=0\r\n", "type": "answer", "pc_id": self._pc_id}


async def _run_new_offer_with_pipeline(manager, ws, pipeline, mock_db):
    _FakeNewPeerConnection.instances = []
    with (
        patch("api.routes.webrtc_signaling.db_client", mock_db),
        patch(
            "api.routes.webrtc_signaling.authorize_workflow_run_start",
            new=AsyncMock(
                return_value=SimpleNamespace(has_quota=True, error_message="")
            ),
        ),
        patch("api.routes.webrtc_signaling.call_concurrency") as mock_concurrency,
        patch(
            "api.routes.webrtc_signaling.SmallWebRTCConnection",
            new=_FakeNewPeerConnection,
        ),
        patch("api.routes.webrtc_signaling.get_ice_servers", return_value=[]),
        patch("api.routes.webrtc_signaling.register_ws_sender"),
        patch("api.routes.webrtc_signaling.run_pipeline_smallwebrtc", new=pipeline),
    ):
        mock_concurrency.acquire_org_slot = AsyncMock(return_value="slot-1")
        mock_concurrency.bind_workflow_run = AsyncMock()

        await manager._handle_offer(
            ws,
            _offer_payload(),
            workflow_id=33,
            workflow_run_id=501,
            user=SimpleNamespace(id=7, provider_id="prov-7"),
            organization_id=11,
            connection_key="conn-1",
            enforce_call_concurrency=True,
            call_concurrency_source="public_embed",
        )

        # The pipeline outcome must be reported promptly (well within 1s).
        tasks = list(manager._pipeline_tasks)
        assert len(tasks) == 1
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=1)

    return _FakeNewPeerConnection.instances[0]


@pytest.mark.asyncio
async def test_pipeline_failure_sends_error_closes_pc_and_completes_run():
    """An org with no model configuration made run_pipeline_smallwebrtc raise
    AttributeError right after connect; the widget stayed "connected"."""
    manager = SignalingManager()
    ws = _ConnectedWebSocket()

    async def failing_pipeline(*args, **kwargs):
        raise AttributeError("'NoneType' object has no attribute 'provider'")

    mock_db = SimpleNamespace(
        get_workflow_run=AsyncMock(
            return_value=SimpleNamespace(id=501, is_completed=False, state="running")
        ),
        update_workflow_run=AsyncMock(),
    )

    pc = await _run_new_offer_with_pipeline(manager, ws, failing_pipeline, mock_db)

    sent = [call.args[0] for call in ws.send_json.await_args_list]
    errors = [m for m in sent if m["type"] == "error"]
    assert len(errors) == 1
    assert errors[0]["payload"]["error_type"] == "pipeline_failed"
    assert errors[0]["payload"]["message"]
    # The exception text is not sent to a public client.
    assert "NoneType" not in errors[0]["payload"]["message"]
    # No "call-ended" that would make the widget report a normal end.
    assert not any(m["type"] == "call-ended" for m in sent)

    pc.disconnect.assert_awaited()
    ws.close.assert_awaited_once()
    assert ws.close.await_args.kwargs["code"] == 1011
    assert "pc-1" not in manager._peer_connections

    mock_db.update_workflow_run.assert_awaited_once()
    update = mock_db.update_workflow_run.await_args.kwargs
    assert update["run_id"] == 501
    assert update["is_completed"] is True
    assert update["state"] == WorkflowRunState.COMPLETED.value
    assert update["state"] != WorkflowRunState.RUNNING.value
    assert manager._pipeline_tasks == set()


@pytest.mark.asyncio
async def test_pipeline_failure_does_not_rewrite_an_already_completed_run():
    manager = SignalingManager()
    ws = _ConnectedWebSocket()

    async def failing_pipeline(*args, **kwargs):
        raise RuntimeError("boom after the call was closed out")

    mock_db = SimpleNamespace(
        get_workflow_run=AsyncMock(
            return_value=SimpleNamespace(id=501, is_completed=True, state="completed")
        ),
        update_workflow_run=AsyncMock(),
    )

    await _run_new_offer_with_pipeline(manager, ws, failing_pipeline, mock_db)

    mock_db.update_workflow_run.assert_not_called()
    assert any(call.args[0]["type"] == "error" for call in ws.send_json.await_args_list)


@pytest.mark.asyncio
async def test_pipeline_success_sends_no_error_and_leaves_run_alone():
    manager = SignalingManager()
    ws = _ConnectedWebSocket()

    async def ok_pipeline(*args, **kwargs):
        return None

    mock_db = SimpleNamespace(
        get_workflow_run=AsyncMock(),
        update_workflow_run=AsyncMock(),
    )

    pc = await _run_new_offer_with_pipeline(manager, ws, ok_pipeline, mock_db)

    sent = [call.args[0] for call in ws.send_json.await_args_list]
    assert [m["type"] for m in sent] == ["answer"]
    pc.disconnect.assert_not_called()
    ws.close.assert_not_called()
    mock_db.update_workflow_run.assert_not_called()
    assert "pc-1" in manager._peer_connections
