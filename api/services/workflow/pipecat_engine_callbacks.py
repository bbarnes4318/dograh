"""Callback factory helpers for :pyclass:`~api.services.workflow.pipecat_engine.PipecatEngine`.

Each helper takes a :class:`PipecatEngine` instance and returns an async
callback function suitable for passing to the various pipeline processors.
Separating these helpers into their own module keeps
``pipecat_engine.py`` focused on high-level engine orchestration logic while
encapsulating the callback implementations here for easier maintenance and
unit-testing.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Optional

from loguru import logger
from pipecat.frames.frames import (
    LLMMessagesAppendFrame,
    TTSSpeakFrame,
    UserIdleTimeoutUpdateFrame,
)
from pipecat.utils.enums import EndTaskReason

from api.schemas.workflow_configurations import (
    CallHygieneConfiguration,
    IdleNudgeConfiguration,
    default_idle_nudges,
)

if TYPE_CHECKING:
    from api.services.workflow.pipecat_engine import PipecatEngine


# ---------------------------------------------------------------------------
# User-idle handling
# ---------------------------------------------------------------------------


DEFAULT_LLM_IDLE_INSTRUCTION = (
    "The user has been quiet. Politely and briefly ask if they're still there "
    "in the language that the user has been speaking so far."
)

# Added to every LLM-generated nudge: a nudge that re-asks or restates is the
# loop the caller is already tuning out of.
NO_REPEAT_IDLE_SUFFIX = (
    " Never repeat a sentence or a question you have already said on this call."
)


def _canned_key(message: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", message.lower()).split())


class UserIdleHandler:
    """Escalate through configured nudges when the caller stops responding.

    Each nudge either speaks a canned line straight to TTS — instant, no model
    round trip, which is what you want at the moment attention is slipping — or
    asks the LLM to generate one, which is what a non-English workflow wants so
    the nudge lands in the caller's language. A nudge marked ``end_call`` ends
    the call after speaking.

    Nudges can carry their own ``after_seconds``, pushed to the aggregator's
    idle controller as the previous nudge fires, so the agent can wait longer
    after each unanswered prompt instead of hanging up on a fixed clock.
    """

    def __init__(
        self,
        engine: "PipecatEngine",
        nudges: Optional[list["IdleNudgeConfiguration"]] = None,
        enabled: bool = True,
        base_timeout: Optional[float] = None,
        call_hygiene: Optional["CallHygieneConfiguration"] = None,
    ):
        self._engine = engine
        self._enabled = enabled
        self._nudges = list(nudges) if nudges else default_idle_nudges()
        self._retry_count = 0
        # The timeout the aggregator was configured with (max_user_idle_timeout),
        # so a reset can put back what a nudge's own after_seconds overrode.
        self._base_timeout = base_timeout
        self._timeout_overridden = False

        # First response: a caller who has never said a word gets one quick
        # nudge and then the call ends, instead of the full idle ladder. The
        # aggregator starts on the short first-response timeout, so mark it
        # overridden — the first caller turn's reset() puts the normal one back.
        self._call_hygiene = call_hygiene
        self._first_response_active = bool(
            call_hygiene is not None
            and call_hygiene.enabled
            and call_hygiene.first_response_timeout_seconds
        )
        self._user_has_spoken = False
        self._first_response_count = 0
        # Canned lines already spoken on this call. The ladder restarts every
        # time the caller speaks, so without this a caller who answers and
        # goes quiet again hears the same "are you still there?" every time.
        self._spoken_canned: set[str] = set()
        if self._first_response_active:
            self._timeout_overridden = True

    async def reset(self):
        """Restart the ladder when the caller becomes active again.

        Restoring the timeout matters as much as the counter: each nudge can
        push its own (longer) ``after_seconds`` to the aggregator as the
        previous one fires, and without putting the original back, the last
        nudge's timeout would stick for the rest of the call — so a caller who
        answered and then went quiet again would wait the escalated silence
        before the first nudge, every time.
        """
        self._retry_count = 0
        self._user_has_spoken = True
        if not self._timeout_overridden:
            return
        restore_to = self._nudges[0].after_seconds if self._nudges else None
        if restore_to is None:
            restore_to = self._base_timeout
        self._timeout_overridden = False
        if not restore_to or self._engine.task is None:
            return
        await self._engine.task.queue_frame(
            UserIdleTimeoutUpdateFrame(timeout=restore_to)
        )

    async def mark_user_spoke(self):
        """Record that the caller spoke without a user turn starting.

        Speech swallowed while muted never fires ``on_user_turn_started``, so
        ``reset()`` is never called for it and the first-response timer would
        treat the caller as silent.
        """
        await self.reset()

    async def handle_idle(self, aggregator):
        """Handle a user-idle event by firing the next nudge in the ladder."""
        if not self._enabled:
            return

        # Terminal tool chain: output is suppressed by the application, so no
        # nudge or canned prompt may be spoken. If nothing is still playing,
        # the chain has nothing left to do — end the call silently.
        if getattr(self._engine, "conversation_output_enabled", True) is False:
            if not (
                getattr(self._engine, "_bot_is_speaking", False)
                or getattr(self._engine, "_queued_speech_mute_state", "idle") != "idle"
            ):
                logger.info("User idle during suppressed output; ending call silently")
                await self._engine.end_call_with_reason(
                    EndTaskReason.USER_IDLE_MAX_DURATION_EXCEEDED.value
                )
            return

        # A call screener is holding the line for the person to pick up:
        # silence is expected, and the screener timer owns ending the call.
        hygiene_state = getattr(self._engine, "call_hygiene", None)
        if getattr(hygiene_state, "screener_hold", False) is True:
            logger.debug("Ignoring user_idle while a call screener holds the line")
            return

        if self._first_response_active and not self._user_has_spoken:
            await self._handle_first_response_idle()
            return

        index = self._retry_count
        # A canned line already said on this call is never said again: move
        # up the ladder instead. The end-call step always runs.
        while (
            index < len(self._nudges)
            and not self._nudges[index].end_call
            and self._nudges[index].message
            and _canned_key(self._nudges[index].message) in self._spoken_canned
        ):
            index += 1
        self._retry_count = index + 1
        logger.debug(f"Handling user_idle, attempt: {self._retry_count}")

        if index >= len(self._nudges):
            # Ran past the configured ladder — treat it as the end.
            await self._engine.end_call_with_reason(
                EndTaskReason.USER_IDLE_MAX_DURATION_EXCEEDED.value
            )
            return

        nudge = self._nudges[index]

        if nudge.message:
            await self._speak_canned(nudge.message)
        else:
            await self._ask_llm(
                aggregator,
                (nudge.llm_instruction or DEFAULT_LLM_IDLE_INSTRUCTION)
                + NO_REPEAT_IDLE_SUFFIX,
            )

        if nudge.end_call:
            await self._engine.end_call_with_reason(
                EndTaskReason.USER_IDLE_MAX_DURATION_EXCEEDED.value
            )
            return

        await self._arm_next_timeout(index + 1)

    async def _handle_first_response_idle(self) -> None:
        """Nudge once, then end a call where the caller has never spoken."""
        step = self._first_response_count
        self._first_response_count += 1
        logger.debug(f"Handling first-response idle, step: {step}")

        if step == 0:
            await self._speak_canned(self._call_hygiene.first_response_nudge)
            if self._engine.task is not None:
                await self._engine.task.queue_frame(
                    UserIdleTimeoutUpdateFrame(
                        timeout=self._call_hygiene.first_response_end_after_seconds
                    )
                )
            return

        await self._engine.end_call_for_hygiene(
            disposition="no_speech",
            tag="no_speech_dead_air",
            abort_immediately=False,
        )

    async def _speak_canned(self, message: str) -> None:
        """Speak a fixed line without going through the LLM."""
        if self._engine.task is None:
            logger.warning("No pipeline task available to speak idle nudge")
            return
        self._spoken_canned.add(_canned_key(message))
        # append_to_context so the model knows it already prompted the caller
        # and doesn't repeat the question on its next turn.
        await self._engine.task.queue_frame(
            TTSSpeakFrame(message, append_to_context=True, persist_to_logs=True)
        )

    async def _ask_llm(self, aggregator, instruction: str) -> None:
        await aggregator.push_frame(
            LLMMessagesAppendFrame(
                [{"role": "user", "content": instruction}], run_llm=True
            )
        )

    async def _arm_next_timeout(self, next_index: int) -> None:
        """Apply the next nudge's own idle timeout, if it sets one."""
        if next_index >= len(self._nudges):
            return
        after_seconds = self._nudges[next_index].after_seconds
        if not after_seconds or self._engine.task is None:
            return
        self._timeout_overridden = True
        await self._engine.task.queue_frame(
            UserIdleTimeoutUpdateFrame(timeout=after_seconds)
        )


def create_user_idle_handler(
    engine: "PipecatEngine",
    nudges: Optional[list["IdleNudgeConfiguration"]] = None,
    enabled: bool = True,
    base_timeout: Optional[float] = None,
    call_hygiene: Optional["CallHygieneConfiguration"] = None,
) -> UserIdleHandler:
    """Return a UserIdleHandler that manages user-idle timeouts with state."""
    return UserIdleHandler(
        engine,
        nudges=nudges,
        enabled=enabled,
        base_timeout=base_timeout,
        call_hygiene=call_hygiene,
    )


# ---------------------------------------------------------------------------
# Max-duration handling
# ---------------------------------------------------------------------------


def create_max_duration_callback(engine: "PipecatEngine"):
    """Return a callback that cancels the task when the hard call limit is exceeded."""

    async def handle_max_duration():
        # HOPWHISTLE_TRANSFER_DURATION_HOTFIX_V1
        # The AI timer belongs to the AI portion of the call. After a transfer
        # attempt starts, allowing this callback to terminate the original ARI
        # channel can drop the customer and the connected human agent at the
        # workflow's configured limit (300 seconds by default).
        if getattr(engine, "_transfer_handoff_started", False) is True:
            logger.info(
                "Max call duration reached after transfer handoff started; "
                "leaving the transferred PSTN call intact"
            )
            return

        logger.debug("Max call duration exceeded. Terminating call")
        await engine.end_call_with_reason(
            EndTaskReason.CALL_DURATION_EXCEEDED.value,
            abort_immediately=True,
        )

    return handle_max_duration


# ---------------------------------------------------------------------------
# Generation-started handling
# ---------------------------------------------------------------------------


def create_generation_started_callback(engine: "PipecatEngine"):
    """Return a callback that resets flags at the start of each LLM generation."""

    async def handle_generation_started():
        logger.debug("LLM generation started in callback processor")
        engine._generation_count += 1
        engine._generation_origin = (engine._node_epoch, engine._caller_turn)
        # Clear reference text from previous generation
        engine._current_llm_generation_reference_text = ""
        # A generation is now under way, so a pending node transition is no
        # longer "about to queue one".
        engine._transition_in_progress = False

    return handle_generation_started


def create_aggregation_correction_callback(engine: "PipecatEngine"):
    """Create a callback that uses engine's reference text to correct corrupted aggregation."""

    def correct_corrupted_aggregation(ref: str, corrupted: str) -> str:
        """Correct corrupted text by aligning it with reference text.

        This is a pure function that doesn't depend on engine instance.
        """
        # 1) Safety check: if ref (minus spaces) is shorter than corrupted, bail out
        # also if corrupted is less than 10 characters, lets also return that since most likely
        # Elevenlabs returned the right alignment
        alnum_corr = "".join(ch for ch in corrupted if ch.isalnum())
        alnum_ref = "".join(ch for ch in ref if ch.isalnum())

        if corrupted in ref or len(alnum_ref) < len(alnum_corr) or len(alnum_corr) < 10:
            return corrupted

        logger.debug(
            f"In correct_corrupted_aggregation: ref: {ref} corrupted: {corrupted}"
        )

        # 2) Find where in `ref` we should start aligning.
        #    We take the first N (N=10) characters of `corrupted`
        #    and look for all their occurrences in `ref`.
        #    We pick the *last* one
        prefix = corrupted[:10]

        # find all start‐indices of that prefix in ref
        starts = [m.start() for m in re.finditer(re.escape(prefix), ref)]
        start_idx = starts[-1] if starts else 0

        # 3) Now run the same two‑pointer scan from start_idx
        i, j = start_idx, 0
        out_chars = []
        while i < len(ref) and j < len(corrupted):
            r_ch, c_ch = ref[i], corrupted[j]
            if r_ch == c_ch:
                out_chars.append(r_ch)
                i += 1
                j += 1

            elif c_ch == " ":
                # extra space in corrupted → skip it
                j += 1

            elif r_ch == " " or r_ch in ".,;:!?":
                # missing structural char in corrupted → emit from ref
                out_chars.append(r_ch)
                i += 1

            else:
                # letter mismatch → best‑effort copy from ref
                out_chars.append(r_ch)
                i += 1
                j += 1

        # 4) A final check - the final created output should be exactly
        # as corrupted sentence sans whitespace.
        alnum_out = "".join([ch for ch in out_chars if ch.isalnum()])
        if alnum_out != alnum_corr:
            return corrupted

        # 5) Join and return exactly what we built
        return "".join(out_chars)

    def correct_aggregation(corrupted: str) -> str:
        reference = engine._current_llm_generation_reference_text

        if not reference:
            return corrupted

        # Apply the correction algorithm
        corrected = correct_corrupted_aggregation(reference, corrupted)
        return corrected

    return correct_aggregation
