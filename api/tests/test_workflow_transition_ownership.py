import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pipecat.processors.aggregators.llm_context import LLMContext

from api.services.workflow.pipecat_engine import PipecatEngine
from api.services.workflow.pipecat_engine_context_composer import (
    compose_functions_for_node,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture
def engine(three_node_workflow):
    engine = PipecatEngine(
        workflow=three_node_workflow,
        call_context_vars={},
        context=LLMContext(),
        llm=Mock(),
        task=AsyncMock(),
    )
    engine._current_node = three_node_workflow.nodes["start"]
    engine._perform_variable_extraction_if_needed = AsyncMock()
    engine._setup_llm_context = AsyncMock()
    return engine


def request():
    return SimpleNamespace(arguments={}, result_callback=AsyncMock())


def properties(call):
    call.result_callback.assert_awaited_once()
    return call.result_callback.await_args.kwargs["properties"]


@pytest.mark.parametrize("change", ["caller", "generation", "reentry", "dispose"])
async def test_superseded_extraction_cannot_speak_or_commit(engine, change):
    edge = engine._current_node.out_edges[0]
    edge.transition_speech = "Please confirm."
    handler = await engine._create_transition_func(edge)

    async def supersede(source):
        if change == "caller":
            engine.mark_caller_turn_started()
        elif change == "generation":
            await engine.create_generation_started_callback()()
        elif change == "dispose":
            engine._call_disposed = True
        else:
            await engine.set_node(source.id)

    engine._perform_variable_extraction_if_needed.side_effect = supersede
    call = request()
    await handler(call)
    assert properties(call).run_llm is False
    engine.task.queue_frame.assert_not_awaited()
    assert engine._current_node.id == "start"
    assert not engine._transition_busy


async def test_request_from_previous_caller_turn(engine):
    await engine.create_generation_started_callback()()
    handler = await engine._create_transition_func(engine._current_node.out_edges[0])
    engine.mark_caller_turn_started()
    call = request()
    await handler(call)
    assert properties(call).run_llm is False
    engine._perform_variable_extraction_if_needed.assert_not_awaited()


async def test_competing_and_duplicate_requests(engine):
    entered, release = asyncio.Event(), asyncio.Event()

    async def extract(source):
        entered.set()
        await release.wait()

    engine._perform_variable_extraction_if_needed.side_effect = extract
    handler = await engine._create_transition_func(engine._current_node.out_edges[0])
    first = asyncio.create_task(handler(request()))
    await asyncio.wait_for(entered.wait(), timeout=1)
    competitor = request()
    await handler(competitor)
    assert properties(competitor).run_llm is False
    release.set()
    await first
    duplicate = request()
    await handler(duplicate)
    assert properties(duplicate).run_llm is False
    assert engine._current_node.id == "agent"
    engine._setup_llm_context.assert_awaited_once()


@pytest.mark.parametrize(
    "mode,line,wait",
    [
        ("auto", "What would you prefer?", True),
        ("auto", "Thank you.", False),
        ("generate", "What would you prefer?", False),
        ("wait", "Please confirm.", True),
    ],
)
async def test_response_policy(engine, mode, line, wait):
    edge = engine._current_node.out_edges[0]
    edge.transition_speech = line
    edge.data.transition_response = mode
    handler = await engine._create_transition_func(edge)
    call = request()
    await handler(call)
    assert engine.task.queue_frame.await_args.args[0].text == line
    assert properties(call).run_llm is (False if wait else None)
    assert engine._current_node.id == "agent"
    if wait:
        next_handler = await engine._create_transition_func(
            engine._current_node.out_edges[0]
        )
        await engine.create_generation_started_callback()()
        await next_handler(request())
        assert engine._current_node.id == "agent"
        engine.mark_caller_turn_started()
        await engine.create_generation_started_callback()()
        await next_handler(request())
        assert engine._current_node.id == "end"


async def test_playback_edge_hidden_and_rejected(engine):
    edge = engine._current_node.out_edges[0]
    edge.transition_on_playback_complete = True
    tools = await compose_functions_for_node(
        node=engine._current_node, custom_tool_manager=None
    )
    assert not tools
    handler = await engine._create_transition_func(edge)
    call = request()
    await handler(call)
    assert properties(call).run_llm is False
    engine._perform_variable_extraction_if_needed.assert_not_awaited()


async def test_generation_changes_while_fetching_recording(engine):
    edge = engine._current_node.out_edges[0]
    edge.data.transition_speech_type = "audio"
    edge.data.transition_speech_recording_id = "42"
    engine._transport_output = AsyncMock()

    async def fetch(recording_pk):
        await engine.create_generation_started_callback()()
        return SimpleNamespace(audio=b"audio", transcript="Question")

    engine._fetch_recording_audio = fetch
    handler = await engine._create_transition_func(edge)
    call = request()
    await handler(call)
    assert properties(call).run_llm is False
    engine._transport_output.queue_frame.assert_not_awaited()
    assert engine._queued_speech_mute_state == "idle"
    assert engine._current_node.id == "start"


async def test_cancellation_releases_transition(engine):
    handler = await engine._create_transition_func(engine._current_node.out_edges[0])
    engine._perform_variable_extraction_if_needed.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await handler(request())
    assert not engine._transition_busy
    assert not engine.is_transition_in_progress()
    assert engine._current_node.id == "start"


async def test_new_caller_during_context_update_does_not_trigger_old_response(engine):
    async def update(node):
        engine.mark_caller_turn_started()

    engine._setup_llm_context.side_effect = update
    handler = await engine._create_transition_func(engine._current_node.out_edges[0])
    call = request()
    await handler(call)
    assert engine._current_node.id == "agent"
    assert properties(call).run_llm is False
    assert not engine.is_transition_in_progress()
