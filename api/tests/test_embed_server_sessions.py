"""Server-bound embed sessions (api/services/embed_server_sessions.py).

The public ``/init`` copies browser ``context_variables`` into the run's
``initial_context``. Agents whose tools trust that context (Holiday Voices'
``hv_session_id``/``hv_session_token``) must be started by the website's
server instead. These tests pin:

* the server path stores exactly the server's context and is org-scoped;
* a ``serverSessionsOnly`` token refuses the anonymous ``/init``, so a browser
  cannot start the agent with context it chose;
* a server-bound session is single use at the signaling endpoint;
* tokens without the setting keep today's behaviour.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from api.services import embed_server_sessions as svc


def _token(**over):
    base = dict(
        id=5,
        token="emb_tok",
        workflow_id=3,
        organization_id=11,
        created_by=7,
        is_active=True,
        expires_at=None,
        usage_limit=None,
        usage_count=0,
        allowed_domains=["demo.holidayvoices.help"],
        settings={"serverSessionsOnly": True},
    )
    base.update(over)
    return SimpleNamespace(**base)


def _patch_db(token):
    db = patch.object(svc, "db_client").start()
    db.get_workflow = AsyncMock(return_value=SimpleNamespace(id=3))
    db.get_embed_tokens_by_workflow = AsyncMock(return_value=[token] if token else [])
    db.create_workflow_run = AsyncMock(return_value=SimpleNamespace(id=99))
    db.create_embed_session = AsyncMock()
    db.increment_embed_token_usage = AsyncMock()
    patch.object(
        svc,
        "prepare_workflow_run_inputs",
        AsyncMock(return_value=SimpleNamespace(definition_id=1)),
    ).start()
    return db


@pytest.fixture(autouse=True)
def _stop():
    yield
    patch.stopall()


@pytest.mark.asyncio
async def test_server_session_stores_server_context_and_marker():
    db = _patch_db(_token())
    session = await svc.create_server_bound_session(
        workflow_id=3,
        organization_id=11,
        initial_context={
            "hv_session_id": "s1",
            "hv_session_token": "t1",
            "provider": "spoofed",
            "embed_server_bound": False,
        },
        ttl_seconds=120,
    )
    ctx = db.create_workflow_run.await_args.kwargs["initial_context"]
    assert ctx["hv_session_id"] == "s1" and ctx["hv_session_token"] == "t1"
    assert ctx["provider"] == "smallwebrtc"
    assert ctx["embed_server_bound"] is True
    assert db.create_workflow_run.await_args.kwargs["organization_id"] == 11
    # Org-scoped lookups: another organization's workflow is never reachable.
    assert db.get_workflow.await_args.kwargs["organization_id"] == 11
    assert db.get_embed_tokens_by_workflow.await_args.args[1] == 11
    assert session.session_token.startswith("emb_session_")
    assert session.workflow_run_id == 99
    remaining = session.expires_at - datetime.now(UTC)
    assert timedelta(seconds=100) < remaining <= timedelta(seconds=120)
    db.increment_embed_token_usage.assert_awaited_once_with(5)


@pytest.mark.asyncio
async def test_server_session_other_org_workflow_is_404():
    db = _patch_db(_token())
    db.get_workflow = AsyncMock(return_value=None)
    with pytest.raises(svc.EmbedSessionError) as err:
        await svc.create_server_bound_session(
            workflow_id=3, organization_id=12, initial_context={}
        )
    assert err.value.status_code == 404
    db.create_workflow_run.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "token,status",
    [
        (None, 409),
        (_token(expires_at=datetime.now(UTC) - timedelta(days=1)), 403),
        (_token(usage_limit=10, usage_count=10), 429),
    ],
)
async def test_server_session_refusals(token, status):
    db = _patch_db(token)
    with pytest.raises(svc.EmbedSessionError) as err:
        await svc.create_server_bound_session(
            workflow_id=3, organization_id=11, initial_context={}
        )
    assert err.value.status_code == status
    db.create_workflow_run.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("ttl", [5, 3600])
async def test_server_session_ttl_bounds(ttl):
    _patch_db(_token())
    with pytest.raises(svc.EmbedSessionError):
        await svc.create_server_bound_session(
            workflow_id=3, organization_id=11, initial_context={}, ttl_seconds=ttl
        )


@pytest.mark.asyncio
async def test_server_session_rejects_oversized_context():
    _patch_db(_token())
    with pytest.raises(svc.EmbedSessionError) as err:
        await svc.create_server_bound_session(
            workflow_id=3,
            organization_id=11,
            initial_context={"x": "y" * (svc.MAX_CONTEXT_BYTES + 1)},
        )
    assert err.value.status_code == 413


@pytest.mark.parametrize(
    "run,used",
    [
        (SimpleNamespace(state="initialized", is_completed=False), False),
        (SimpleNamespace(state="running", is_completed=False), True),
        (SimpleNamespace(state="completed", is_completed=True), True),
    ],
)
def test_session_single_use_only_for_server_bound_tokens(run, used):
    assert svc.session_already_used(_token(), run) is used
    # Tokens without the setting keep today's behaviour (reconnects allowed).
    assert svc.session_already_used(_token(settings={}), run) is False


def _request(origin="https://demo.holidayvoices.help"):
    return SimpleNamespace(
        headers={"origin": origin, "user-agent": "pytest"},
        client=SimpleNamespace(host="127.0.0.1"),
    )


@pytest.mark.asyncio
async def test_public_init_refuses_server_bound_token():
    from api.routes import public_embed

    db = patch.object(public_embed, "db_client").start()
    db.get_embed_token_by_token = AsyncMock(return_value=_token())
    db.create_workflow_run = AsyncMock()
    req = public_embed.InitEmbedRequest(
        token="emb_tok",
        context_variables={"hv_session_id": "forged", "hv_session_token": "forged"},
    )
    with pytest.raises(HTTPException) as err:
        await public_embed.initialize_embed_session(
            _request(), req, SimpleNamespace(headers={})
        )
    assert err.value.status_code == 403
    db.create_workflow_run.assert_not_called()


@pytest.mark.asyncio
async def test_public_signaling_refuses_replayed_server_session():
    from api.routes.webrtc_signaling import public_signaling_websocket

    ws = SimpleNamespace(
        headers={"origin": "https://demo.holidayvoices.help"}, close=AsyncMock()
    )
    db = patch("api.routes.webrtc_signaling.db_client").start()
    mgr = patch("api.routes.webrtc_signaling.signaling_manager").start()
    db.get_embed_session_by_token = AsyncMock(
        return_value=SimpleNamespace(
            expires_at=None, embed_token_id=5, workflow_run_id=99
        )
    )
    db.get_embed_token_by_id = AsyncMock(return_value=_token())
    db.get_workflow_run = AsyncMock(
        return_value=SimpleNamespace(workflow_id=3, state="running", is_completed=False)
    )
    db.get_user_by_id = AsyncMock(return_value=SimpleNamespace(id=7))
    mgr.handle_websocket = AsyncMock()

    await public_signaling_websocket(ws, "emb_session_x")

    ws.close.assert_awaited_once()
    assert ws.close.await_args.kwargs.get("reason") == "session_already_used"
    mgr.handle_websocket.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "settings", [{}, {"serverSessionsOnly": True}, {"quantumInternal": True}]
)
async def test_quantum_refuses_non_dedicated_workflow(settings):
    db = _patch_db(_token(settings=settings))
    with pytest.raises(svc.EmbedSessionError) as err:
        await svc.create_server_bound_session(
            workflow_id=3,
            organization_id=11,
            initial_context={},
            require_quantum_internal=True,
            origin="https://demo.holidayvoices.help",
        )
    assert err.value.status_code == 403
    db.create_workflow_run.assert_not_called()


@pytest.mark.asyncio
async def test_quantum_marker_is_server_controlled(monkeypatch):
    monkeypatch.setenv("QUANTUM_INTERNAL_WORKFLOW_ID", "3")
    monkeypatch.setenv("QUANTUM_INTERNAL_ORGANIZATION_ID", "11")
    monkeypatch.setenv(
        "QUANTUM_INTERNAL_BROWSER_ORIGIN", "https://demo.holidayvoices.help"
    )
    db = _patch_db(
        _token(settings={"serverSessionsOnly": True, "quantumInternal": True})
    )
    await svc.create_server_bound_session(
        workflow_id=3,
        organization_id=11,
        initial_context={
            "quantum_internal_session": False,
            "quantum_session_id": str(uuid4()),
        },
        require_quantum_internal=True,
        origin="https://demo.holidayvoices.help",
    )
    assert (
        db.create_workflow_run.await_args.kwargs["initial_context"][
            "quantum_internal_session"
        ]
        is True
    )


@pytest.mark.asyncio
async def test_quantum_refuses_wrong_origin():
    db = _patch_db(
        _token(settings={"serverSessionsOnly": True, "quantumInternal": True})
    )
    with pytest.raises(svc.EmbedSessionError):
        await svc.create_server_bound_session(
            workflow_id=3,
            organization_id=11,
            initial_context={},
            require_quantum_internal=True,
            origin="https://wrong.example",
        )
    db.create_workflow_run.assert_not_called()


@pytest.mark.asyncio
async def test_quantum_signaling_rejects_origin_mismatch():
    from api.routes.webrtc_signaling import public_signaling_websocket

    ws = SimpleNamespace(
        headers={"origin": "https://demo.holidayvoices.help"}, close=AsyncMock()
    )
    db = patch("api.routes.webrtc_signaling.db_client").start()
    mgr = patch("api.routes.webrtc_signaling.signaling_manager").start()
    db.get_embed_session_by_token = AsyncMock(
        return_value=SimpleNamespace(
            expires_at=datetime.now(UTC) + timedelta(seconds=90),
            embed_token_id=5,
            workflow_run_id=99,
            origin="https://different.example",
        )
    )
    db.get_embed_token_by_id = AsyncMock(
        return_value=_token(
            settings={"serverSessionsOnly": True, "quantumInternal": True}
        )
    )
    db.get_workflow_run = AsyncMock(
        return_value=SimpleNamespace(
            workflow_id=3,
            state="initialized",
            is_completed=False,
            initial_context={"quantum_internal_session": True},
        )
    )
    await public_signaling_websocket(ws, "emb_session_x")
    assert ws.close.await_args.kwargs["reason"] == "Internal session unavailable"
    mgr.handle_websocket.assert_not_called()


@pytest.mark.asyncio
async def test_dedicated_token_cannot_use_ordinary_server_session():
    db = _patch_db(
        _token(settings={"serverSessionsOnly": True, "quantumInternal": True})
    )
    with pytest.raises(svc.EmbedSessionError):
        await svc.create_server_bound_session(
            workflow_id=3, organization_id=11, initial_context={}
        )
    db.create_workflow_run.assert_not_called()
