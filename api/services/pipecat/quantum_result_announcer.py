"""Receipt-only announcements on the existing private Quantum voice pipeline."""

from __future__ import annotations

import asyncio
from typing import Any

from pipecat.frames.frames import TTSSpeakFrame


def outcome_text(outcome: dict) -> str | None:
    state = outcome.get("state")
    done, total = outcome.get("completed"), outcome.get("total")
    if (
        type(done) is not int
        or type(total) is not int
        or not 0 <= done <= total <= 8
        or not total
    ):
        return None
    steps = outcome.get("steps")
    if not isinstance(steps, list) or len(steps) != total:
        return None
    completed = [
        s for s in steps if isinstance(s, dict) and s.get("status") == "completed"
    ]
    if len(completed) != done:
        return None
    if state == "completed" and done == total:
        kinds = {
            "appointment": "appointment booking",
            "appointment_reschedule": "appointment rescheduling",
            "callback": "callback task",
            "followup": "follow-up task",
            "prepare": "application draft, not a submission",
            "deferred": "issuance-dependent follow-up intent",
            "dial": "call reservation, not confirmed contact",
            "communication": "communication submission record, not confirmed delivery",
        }
        labels = [kinds.get(s.get("capability")) for s in completed]
        if any(label is None for label in labels):
            return "The reviewed workflow has been recorded."
        if total == 1:
            if completed[0].get("capability") == "appointment":
                return "Your appointment booking has been recorded."
            return f"Recorded: {labels[0]}."
        return (
            f"All {total} reviewed operations have been recorded, including "
            + " and ".join(dict.fromkeys(labels))
            + "."
        )
    if state == "cancelled":
        return f"The remaining workflow was cancelled. {done} of {total} operations were recorded."
    if state == "expired":
        return f"The workflow expired. {done} of {total} operations were recorded."
    if state == "failed":
        return f"An operation could not be completed. {done} of {total} were recorded. Review the result before retrying."
    if state == "uncertain":
        return f"An operation is unconfirmed. {done} of {total} were verified. Check history before retrying."
    if state == "partial" and 0 < done < total:
        return f"{done} of {total} reviewed operations have been recorded. The rest are not yet confirmed."
    return None


class QuantumResultAnnouncer:
    def __init__(self, engine: Any, session_id: str, turn_observer: Any):
        self.engine = engine
        self.session_id = session_id
        self.revision = -1
        self.active_turn = None
        self.seen_turn = False
        self.last = None
        self.lock = asyncio.Lock()

        @turn_observer.event_handler("on_turn_started")
        async def on_start(_observer, number):
            self.seen_turn = True
            self.active_turn = number

        @turn_observer.event_handler("on_turn_ended")
        async def on_end(_observer, number, _duration, _interrupted):
            if self.active_turn == number:
                self.active_turn = None

    async def offer(self, payload: dict):
        async with self.lock:
            if payload.get("sessionId") != self.session_id:
                return
            revision = payload.get("revision")
            if type(revision) is not int or revision < self.revision:
                return
            self.revision = revision
            outcome = payload.get("outcome")
            if not isinstance(outcome, dict):
                return
            plan_id, digest = outcome.get("planId"), outcome.get("digest")
            if not isinstance(plan_id, str) or not isinstance(digest, str):
                return
            text = outcome_text(outcome)
            key = (plan_id, digest, outcome.get("state"), outcome.get("completed"))
            if not text or key == self.last:
                return
            # Wait for the next server snapshot instead of queuing over a user turn,
            # another bot response or a terminated/initializing call.
            if (
                not self.seen_turn
                or self.active_turn is not None
                or self.engine._bot_is_speaking
                or self.engine._call_disposed
                or not self.engine.output_gate.enabled
                or self.engine.task is None
            ):
                return
            self.last = key
            await self.engine.task.queue_frame(
                TTSSpeakFrame(text, append_to_context=True)
            )


# The signaling manager starts the pipeline in its own worker. This is only a
# local delivery registry, never the session authority (which is NetEnroll).
_announcers: dict[int, QuantumResultAnnouncer] = {}


def register_announcer(run_id: int, announcer: QuantumResultAnnouncer):
    _announcers[run_id] = announcer


def unregister_announcer(run_id: int, announcer: QuantumResultAnnouncer):
    if _announcers.get(run_id) is announcer:
        _announcers.pop(run_id, None)


async def deliver_quantum_outcome(run_id: int, payload: dict):
    announcer = _announcers.get(run_id)
    if announcer is not None:
        await announcer.offer(payload)
