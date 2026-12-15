import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import pytest
from pipecat.frames.frames import InterruptionFrame
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.inception.llm import InceptionLLMService

from api.services.pipecat.service_factory import DograhInceptionLLMService
from api.services.workflow.pipecat_engine import (
    PipecatEngine,
    _clean_transition_message,
)
from api.services.workflow.turn_guard import unsupported_terminal

REQUEST = "A few more details would be great."


@pytest.mark.parametrize(
    "text",
    [
        REQUEST,
        "Tell me more.",
        "Sure.",
        "Maybe.",
        "What's the pricing?",
        "How does that work?",
        "What's the catch?",
        "Send me some information.",
        "I'm interested.",
        "I already buy calls.",
        "I can hear you now.",
        "Can you repeat that?",
    ],
)
def test_interest(text):
    assert unsupported_terminal([{"role": "user", "content": text}], "declined")


@pytest.mark.parametrize(
    "text",
    [
        "Not interested.",
        "No thanks",
        "I'm interested but do not call again",
        "Stop calling me",
        "Please hang up",
    ],
)
def test_stop(text):
    assert not unsupported_terminal([{"role": "user", "content": text}], "declined")


def setup_turn(end=False, mode="auto"):
    e = PipecatEngine.__new__(PipecatEngine)
    edge = NS(
        id="edge",
        source="sales",
        target="next",
        label="declined",
        data=NS(transition_response=mode),
    )
    e._current_node = NS(id="sales", out_edges=[edge], is_end=False)
    e._caller_turn = e._generation_count = e._workflow_run_id = 1
    e._call_disposed = e._transition_busy = False
    e._committed_turn = None
    e._opening_queued = True
    e.context = NS(messages=[{"role": "user", "content": REQUEST}])
    e.workflow = NS(nodes={"next": NS(id="next", name="Next", is_end=end)})
    e._perform_variable_extraction_if_needed = AsyncMock()
    e.task = NS(queue_frame=AsyncMock())

    async def enter(node):
        e._current_node = e.workflow.nodes[node]

    e.set_node = AsyncMock(side_effect=enter)
    e.end_call_with_reason = AsyncMock()
    return e, edge, NS(result_callback=AsyncMock(), arguments={})


async def test_bad_selection_then_explicit_decline():
    e, edge, p = setup_turn(True)
    f = await e._create_transition_func(
        "decline", "next", "Understood. Sorry to bother you.", edge=edge
    )
    await f(p)
    e.task.queue_frame.assert_not_awaited()
    e.set_node.assert_not_awaited()
    assert p.result_callback.call_args.kwargs["properties"].run_llm
    e.mark_caller_turn_started()
    e.context.messages.append({"role": "user", "content": "No thanks."})
    await f(p)
    props = p.result_callback.call_args.kwargs["properties"]
    assert props.run_llm is False
    await props.on_context_updated()
    e.end_call_with_reason.assert_awaited_once()


@pytest.mark.parametrize(
    "mode,expected", [("auto", False), ("wait", False), ("generate", None)]
)
async def test_question(mode, expected):
    e, edge, p = setup_turn(mode=mode)
    f = await e._create_transition_func(
        "next", "next", "What else would you like to know?", edge=edge
    )
    await f(p)
    props = p.result_callback.call_args.kwargs["properties"]
    assert props.run_llm is expected
    assert e.task.queue_frame.call_args.args[0].append_to_context == (expected is False)
    assert not _clean_transition_message(
        "I'll wait for your response before moving forward."
    )


@pytest.mark.parametrize("interrupt", [True, False])
async def test_race(interrupt):
    e, edge, p = setup_turn()
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(node):
        started.set()
        await release.wait()

    e._perform_variable_extraction_if_needed.side_effect = slow
    f = await e._create_transition_func("next", "next", "Question?", edge=edge)
    task = asyncio.create_task(f(p))
    await asyncio.wait_for(started.wait(), 1)
    await f(NS(result_callback=AsyncMock()))
    if interrupt:
        e.mark_caller_turn_started()
    release.set()
    await task
    assert (
        e.set_node.await_count == e.task.queue_frame.await_count == int(not interrupt)
    )


async def test_interrupt_discards_deferred_and_late_output():
    service = DograhInceptionLLMService(api_key="test")

    async def delayed(context):
        service._pending_node_transition_function_calls = [object()]
        await service.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)
        await service._push_llm_text("obsolete")
        await service._run_or_defer_function_calls([object()], text_generated=True)

    with (
        patch.object(InceptionLLMService, "_process_context", side_effect=delayed),
        patch.object(InceptionLLMService, "process_frame"),
        patch.object(InceptionLLMService, "_push_llm_text") as text,
        patch.object(InceptionLLMService, "_run_or_defer_function_calls") as calls,
    ):
        await service._process_context(NS(messages=[]))
        assert not service._pending_node_transition_function_calls
        text.assert_not_awaited()
        calls.assert_not_awaited()


async def test_stream_closes_after_interrupt():
    from pipecat.tests import MockLLMService

    service = DograhInceptionLLMService(api_key="test")
    received = []

    class Stream:
        close = AsyncMock()

        async def __aiter__(self):
            for chunk in MockLLMService.create_text_chunks("First part. Second part."):
                yield chunk
                service._active_request = None

    stream = Stream()
    with (
        patch.object(InceptionLLMService, "get_chat_completions", return_value=stream),
        patch.object(service, "_push_llm_text", side_effect=received.append),
        patch.object(service, "start_ttfb_metrics"),
        patch.object(service, "stop_ttfb_metrics"),
    ):
        await service._process_context(NS(messages=[]))
    assert received == ["First part"]
    stream.close.assert_awaited_once()


async def test_stage_log_omits_transcript():
    from pipecat.frames.frames import LLMFullResponseEndFrame, LLMTextFrame

    from api.services.pipecat.realtime_feedback_observer import RealtimeFeedbackObserver

    observer = RealtimeFeedbackObserver(
        AsyncMock(), timeline_context=lambda: {"run": 11}
    )
    with patch("api.services.pipecat.realtime_feedback_observer.logger.info") as log:
        for frame in [LLMTextFrame("private question?"), LLMFullResponseEndFrame()]:
            await observer.on_push_frame(
                NS(
                    frame=frame,
                    direction=FrameDirection.DOWNSTREAM,
                    source=NS(id=1),
                    timestamp=20,
                )
            )
        record = log.call_args.args[1]
        assert record["ends_question"] and record["run"] == 11
        assert "private" not in str(record)


async def test_direct_tool_retry_is_bounded_and_opt_out_is_immediate():
    from api.services.workflow.pipecat_engine_custom_tools import CustomToolManager

    engine, _, params = setup_turn()
    tool = CustomToolManager(engine)
    tool._play_config_message = AsyncMock(return_value=False)
    handler = tool._create_end_call_handler(NS(definition={}), "end_call")
    for retry in (True, False):
        await handler(params)
        assert params.result_callback.call_args.kwargs["properties"].run_llm is retry
        engine.end_call_with_reason.assert_not_awaited()
    engine.mark_caller_turn_started()
    engine.context.messages.append({"role": "user", "content": "No more calls please."})
    await handler(params)
    engine.end_call_with_reason.assert_awaited_once()
    assert engine.end_call_with_reason.call_args.kwargs["abort_immediately"]


@pytest.mark.parametrize("allow", [True, False])
async def test_fixed_question_respects_destination_interruption_policy(allow):
    from pipecat.frames.frames import BotStartedSpeakingFrame, BotStoppedSpeakingFrame

    engine, edge, params = setup_turn()
    engine.workflow.nodes["next"].allow_interrupt = allow
    engine._mute_pipeline = False
    engine._playback_complete = asyncio.Event()
    engine._playback_complete.set()
    f = await engine._create_transition_func("next", "next", "Tell me more?", edge=edge)
    await f(params)
    assert await engine.should_mute_user(BotStartedSpeakingFrame()) is not allow
    assert not await engine.should_mute_user(BotStoppedSpeakingFrame())
    assert not engine.is_transition_in_progress()


@pytest.mark.parametrize(
    "text,route,blocked",
    [
        ("A few more details would be great.", "stop___hostile end_dnc", True),
        (
            "I'm not interested in buying calls, but I am interested in paying per app.",
            "declined",
            True,
        ),
        ("No thanks.", "end_dnc", True),
        ("No thanks.", "declined", False),
        ("I already buy calls.", "end_dnc", True),
        ("I'm interested but do not call again.", "end_dnc", False),
        ("Stop calling me.", "end_dnc", False),
        ("Quiero más detalles.", "end_dnc", True),
        ("No me llamen.", "end_dnc", False),
        ("What if I said stop calling?", "end_dnc", True),
        ("Hello?", "hostile", True),
    ],
)
def test_terminal_evidence(text, route, blocked):
    assert unsupported_terminal([{"role": "user", "content": text}], route) is blocked


def test_terminal_evidence_requires_user_speech():
    assert unsupported_terminal(
        [{"role": "assistant", "content": "Do not call."}], "end_dnc"
    )


async def test_playback_transition_cannot_bypass_terminal_evidence():
    engine, edge, params = setup_turn(end=True)
    engine.resume_conversation_output = lambda: None
    engine.workflow.nodes["next"].name = "Do Not Call / Hostile"
    await engine.transition_after_playback(edge, params)
    engine.set_node.assert_not_awaited()
    engine.end_call_with_reason.assert_not_awaited()
    assert params.result_callback.call_args.args[0]["reason"] == "continue_conversation"
