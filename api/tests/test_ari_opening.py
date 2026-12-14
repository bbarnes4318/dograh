import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from aiohttp import web
from pipecat.frames.frames import ErrorFrame

from api.services.pipecat.event_handlers import register_event_handlers
from api.services.telephony.providers.ari.provider import ARIProvider


async def test_media_requires_both_legs_and_answer():
    app = web.Application()
    members = ["caller"]
    state = "Ringing"

    async def bridge(request):
        return web.json_response({"channels": members})

    async def channel(request):
        return web.json_response({"state": state})

    app.router.add_get("/ari/bridges/b", bridge)
    app.router.add_get("/ari/channels/caller", channel)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        provider = ARIProvider(
            {"ari_endpoint": f"http://127.0.0.1:{runner.addresses[0][1]}"}
        )
        run = SimpleNamespace(
            gathered_context={
                "call_id": "caller",
                "ext_channel_id": "media",
                "bridge_id": "b",
            }
        )
        with pytest.raises(TimeoutError):
            await provider._wait_for_media(1001, 1, run, timeout=0.15)
        members.append("media")
        with pytest.raises(TimeoutError):
            await provider._wait_for_media(1001, 1, run, timeout=0.15)
        state = "Up"
        assert await provider._wait_for_media(1001, 1, run) == "caller"
    finally:
        await runner.cleanup()


@pytest.mark.parametrize("fatal", [True, False])
async def test_pipeline_error_policy(fatal):
    handlers = {}
    task = Mock()
    task.event_handler.side_effect = lambda name: (
        lambda fn: handlers.setdefault(name, fn)
    )
    engine = Mock(end_call_with_reason=AsyncMock())
    register_event_handlers(
        task,
        Mock(),
        1002,
        engine,
        Mock(),
        Mock(),
        Mock(),
        Mock(),
        audio_config=SimpleNamespace(pipeline_sample_rate=8000),
    )
    with (
        patch(
            "api.services.pipecat.event_handlers.db_client.get_workflow_run_by_id",
            new=AsyncMock(return_value=None),
        ),
        patch(
            "api.services.pipecat.event_handlers._capture_call_event", new=AsyncMock()
        ),
    ):
        await handlers["on_pipeline_error"](
            task, ErrorFrame(error="transport", fatal=fatal)
        )
        await asyncio.sleep(0)
    assert engine.end_call_with_reason.await_count == int(fatal)


async def test_pipeline_finalization_is_claimed_before_first_await():
    handlers = {}
    task = Mock()
    task.event_handler.side_effect = lambda name: (
        lambda fn: handlers.setdefault(name, fn)
    )
    entered, release = asyncio.Event(), asyncio.Event()

    async def drain_observers():
        entered.set()
        await release.wait()
        raise RuntimeError("fixture stops before external persistence")

    task.wait_for_observers = AsyncMock(side_effect=drain_observers)
    register_event_handlers(
        task,
        Mock(),
        1003,
        Mock(),
        Mock(),
        Mock(),
        Mock(),
        Mock(),
        audio_config=SimpleNamespace(pipeline_sample_rate=8000),
    )
    first = asyncio.create_task(handlers["on_pipeline_finished"](task, Mock()))
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        await asyncio.wait_for(
            handlers["on_pipeline_finished"](task, Mock()), timeout=1
        )
        task.wait_for_observers.assert_awaited_once()
    finally:
        release.set()
        with pytest.raises(RuntimeError, match="fixture stops"):
            await first
