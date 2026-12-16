from unittest.mock import AsyncMock, Mock

import pytest
from pipecat.frames.frames import ErrorFrame

from api.routes.reports import _classify_run
from api.services.pipecat import event_handlers
from api.services.pipecat.call_hygiene import classify_utterance
from api.services.pipecat.run_pipeline import _vad_params
from api.services.workflow.call_outcome import resolve_outcome


def classify(text, disposition="user_qualified", **fields):
    return _classify_run(
        f"[0] assistant: Hello\n[1] user: {text}",
        disposition,
        [],
        None,
        gathered_context=fields,
    )


@pytest.mark.parametrize(
    "text,kind",
    [
        ("Colossus by Google", "screener"),
        ("Recording this call for the person you're trying to reach", "screener"),
        ("Please stay online while we connect your call", "machine"),
        ("Our office hours are", "machine"),
        ("Dial your party's extension", "machine"),
        ("Please press 1", "machine"),
        ("Please send a text message and I will get back to you", "machine"),
    ],
)
def test_machine_rules(text, kind):
    assert classify_utterance(text, False) == kind
    assert classify(text, cpa_email_ready=True)["result"] == "Voicemail"


@pytest.mark.parametrize(
    "reason,expected",
    [
        ("declined", "Not interested"),
        ("hostile", "Hostile refusal"),
        ("wrong_number", "Wrong number"),
        ("busy", "Busy"),
        ("removal_requested", "DNC / remove request"),
        ("voicemail", "Voicemail"),
        ("cpa_callback_requested", "Callback requested"),
        ("cpa_info_requested", "Information requested"),
    ],
)
def test_end_reason_overrides_legacy_qualification(reason, expected):
    fields = {"extracted_variables": {"end_reason": reason}}
    assert resolve_outcome(fields, "user_qualified") == reason
    assert classify("Hello", **fields)["result"] == expected


def test_contact_and_refusal_precedence():
    assert (
        classify("Okay", "user_hangup", email="x@example.com")["result"]
        == "Information requested"
    )
    assert classify("Okay", "user_hangup", cpa_callback_ready="yes")["reason"] is None
    assert (
        classify("Not interested", cpa_email_ready=True)["result"] == "Not interested"
    )
    assert classify("Hello", cpa_email_ready="false")["result"] == "Ended by agent"
    assert (
        classify("Hello", dnc=True, cpa_callback_ready=True)["result"]
        == "DNC / remove request"
    )


def test_vad_is_transport_specific():
    assert _vad_params(True).stop_secs == 0.65
    assert _vad_params(False).stop_secs == 0.2


async def test_provider_recovery_and_terminal_diagnostics(monkeypatch):
    handlers = {}
    task = Mock()
    task.event_handler.side_effect = lambda name: (
        lambda fn: handlers.setdefault(name, fn)
    )
    engine = Mock(_gathered_context={}, end_call_with_reason=AsyncMock())
    engine.is_call_disposed.return_value = False
    monkeypatch.setattr(
        event_handlers.db_client, "get_workflow_run_by_id", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(event_handlers, "_capture_call_event", AsyncMock())
    event_handlers.register_event_handlers(
        task, Mock(), 1, engine, Mock(), Mock(), Mock(), Mock(), audio_config=None
    )
    handler = handlers["on_pipeline_error"]
    frame = ErrorFrame(
        "WebSocket interrupted", exception=ConnectionResetError("reset"), processor=task
    )
    await handler(task, frame)
    engine.end_call_with_reason.assert_not_awaited()
    frame.fatal = True
    await handler(task, frame)
    engine.end_call_with_reason.assert_awaited_once_with(
        "pipeline_error", abort_immediately=True
    )
    assert (
        engine._gathered_context["error_detail"]["exception_type"]
        == "ConnectionResetError"
    )
    assert (
        engine._gathered_context["reason"]
        == "pipeline_error: Mock: ConnectionResetError: reset"
    )


@pytest.mark.parametrize("interruptible", [True, False])
async def test_pstn_greeting_mute_expires_even_if_bot_stop_is_lost(
    monkeypatch, interruptible
):
    from pipecat.frames.frames import (
        BotSpeakingFrame,
        BotStartedSpeakingFrame,
        BotStoppedSpeakingFrame,
        Frame,
    )

    from api.enums import MuteReason
    from api.services.pipecat import run_pipeline

    clock = Mock()
    monkeypatch.setattr(run_pipeline, "time", clock)
    engine = Mock(should_mute_user=AsyncMock(return_value=False))
    engine.get_mute_reason.return_value = (
        MuteReason.NO_INTERRUPT if not interruptible else None
    )
    guard = run_pipeline._create_user_mute_strategies(
        engine,
        realtime_provider=None,
        telephony=True,
        start_allow_interrupt=interruptible,
    )[-1]
    clock.monotonic.return_value = 0
    assert await guard.process_frame(Frame())
    clock.monotonic.return_value = 2.1
    assert not await guard.process_frame(Frame())
    engine.should_mute_user.return_value = not interruptible
    assert await guard.process_frame(BotStartedSpeakingFrame())
    clock.monotonic.return_value = 3.5
    assert await guard.process_frame(Frame())
    clock.monotonic.return_value = 3.7
    assert await guard.process_frame(Frame()) is not interruptible
    clock.monotonic.return_value = 4.0
    assert await guard.process_frame(BotSpeakingFrame()) is not interruptible
    clock.monotonic.return_value = 4.6
    assert await guard.process_frame(Frame()) is not interruptible
    clock.monotonic.return_value = 6.1
    assert not await guard.process_frame(Frame())
    engine.should_mute_user.return_value = False
    assert not await guard.process_frame(BotStoppedSpeakingFrame())
    assert not await guard.process_frame(BotStartedSpeakingFrame())
