"""Keep what the caller says while their audio is muted, and replay it after.

The user context aggregator mutes the caller for several legitimate reasons —
the current node has ``allow_interrupt=False``, a transition line or tool
message is playing, a function call is running, the first bot turn hasn't
finished yet. While muted it *drops* every ``TranscriptionFrame`` (see
``LLMUserAggregator._maybe_mute_frame``), so anything the caller said during
that window is gone: the agent finishes its disclaimer and answers a question
nobody asked, while the caller's "I'm not interested" never reaches the model.

This processor sits between STT and the user aggregator. Frames travel:

    STT -> MutedSpeechBufferProcessor -> user aggregator      (downstream)
    user aggregator -> MutedSpeechBufferProcessor -> STT      (upstream)

so bot-speaking frames update the aggregator's (and the engine's) mute state
*before* they reach us, and transcriptions reach us *before* the aggregator
would drop them. While the caller is muted we swallow their transcriptions and
hold the text; once they're unmuted we append it to the LLM context as a user
message so the agent actually answers it.

Replay appends the message rather than re-emitting speech frames: the
aggregator's turn strategies own turn boundaries, and synthesising a turn from
outside would fight them.
"""

import asyncio
import time
from collections import deque
from typing import Awaitable, Callable, Optional

from loguru import logger

from api.enums import MuteReason
from pipecat.frames.frames import (
    CancelFrame,
    EndFrame,
    Frame,
    LLMMessagesAppendFrame,
    TranscriptionFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

# How much muted speech to keep. A caller talking over a long disclaimer can
# produce a lot of text; only the tail of it is worth replaying.
DEFAULT_MAX_BUFFERED_CHARS = 600

# Muted speech older than this is stale — the conversation has moved on and
# replaying it would confuse more than it helps.
DEFAULT_MAX_BUFFER_AGE_SECONDS = 45.0

# After a replay, how long to wait for the LLM to start generating before
# forcing a run. Appending a user message only helps if something runs the LLM.
DEFAULT_REPLAY_GENERATION_TIMEOUT_SECONDS = 1.5

# Prefix that tells the model this text arrived while it was talking, so it can
# react to it rather than treat it as a fresh, well-timed turn.
REPLAY_PREFIX = "[The caller said this while you were still speaking] "


class MutedSpeechBufferProcessor(FrameProcessor):
    """Buffer caller transcriptions produced while muted and replay them later.

    Args:
        is_muted: Returns whether the user aggregator is currently muting the
            caller. Read straight off the aggregator so every mute strategy is
            covered, not just the engine's own callback.
        mute_reason: Returns the engine's reason for the current mute (see
            :class:`api.enums.MuteReason`), or ``None``. Used only to skip
            buffering during call teardown.
        suppress_generation: Returns True when a generation is already on its
            way (a node transition queues one), so the replay rides it instead
            of asking for a second one.
        generation_count: Optional callable returning how many LLM generations
            have started. When given, a replay that is not followed by a new
            generation within ``replay_generation_timeout_seconds`` forces an
            LLM run so the caller isn't left in silence.
        replay_generation_timeout_seconds: How long to wait for that generation.
        on_replay: Optional async callback invoked with the replayed text, so
            callers can record it in the transcript the aggregator never saw.
        on_capture: Optional async callback invoked each time caller speech is
            swallowed while muted, so callers can tell the caller did speak
            (e.g. the first-response idle timer).
        max_buffered_chars: Cap on retained text.
        max_buffer_age_seconds: Drop buffered text older than this.
    """

    def __init__(
        self,
        *,
        is_muted: Callable[[], bool],
        mute_reason: Callable[[], Optional[str]],
        suppress_generation: Optional[Callable[[], bool]] = None,
        generation_count: Optional[Callable[[], int]] = None,
        replay_generation_timeout_seconds: float = (
            DEFAULT_REPLAY_GENERATION_TIMEOUT_SECONDS
        ),
        on_replay: Optional[Callable[[str], Awaitable[None]]] = None,
        on_capture: Optional[Callable[[], Awaitable[None]]] = None,
        max_buffered_chars: int = DEFAULT_MAX_BUFFERED_CHARS,
        max_buffer_age_seconds: float = DEFAULT_MAX_BUFFER_AGE_SECONDS,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._is_muted = is_muted
        self._mute_reason = mute_reason
        self._suppress_generation = suppress_generation
        self._generation_count = generation_count
        self._replay_generation_timeout = replay_generation_timeout_seconds
        self._replay_check_task: Optional[asyncio.Task] = None
        self._on_replay = on_replay
        self._on_capture = on_capture
        self._max_buffered_chars = max_buffered_chars
        self._max_buffer_age_seconds = max_buffer_age_seconds

        self._buffered: deque[tuple[float, str]] = deque()
        self._ended = False

    @property
    def buffered_text(self) -> str:
        """The text currently held, joined and trimmed to the cap."""
        text = " ".join(text for _, text in self._buffered)
        if len(text) > self._max_buffered_chars:
            # Keep the tail: the last thing said is the most actionable.
            text = text[-self._max_buffered_chars :].lstrip()
        return text

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if isinstance(frame, (EndFrame, CancelFrame)):
            self._ended = True
            self._discard()
            self._cancel_replay_check()
            await self.push_frame(frame, direction)
            return

        if (
            direction == FrameDirection.DOWNSTREAM
            and isinstance(frame, TranscriptionFrame)
            and self._should_buffer()
        ):
            if self._capture(frame) and self._on_capture is not None:
                try:
                    await self._on_capture()
                except Exception as exc:  # bookkeeping must not break the pipeline
                    logger.warning(f"Muted-speech capture callback failed: {exc}")
            # Swallow it: the aggregator would drop it anyway, and letting it
            # through would only log a suppressed frame.
            return

        await self.push_frame(frame, direction)
        await self._maybe_replay()

    def _should_buffer(self) -> bool:
        if self._ended:
            return False
        try:
            if not self._is_muted():
                return False
            # Teardown: the call is ending, nothing to replay into.
            return self._mute_reason() != MuteReason.SHUTDOWN
        except Exception as exc:  # never let bookkeeping break the pipeline
            logger.warning(f"Muted-speech buffer could not read mute state: {exc}")
            return False

    def _capture(self, frame: TranscriptionFrame) -> bool:
        text = (frame.text or "").strip()
        if not text:
            return False
        now = time.monotonic()
        self._drop_stale(now)
        self._buffered.append((now, text))
        return True

    def _discard(self) -> None:
        self._buffered.clear()

    def _drop_stale(self, now: float) -> None:
        cutoff = now - self._max_buffer_age_seconds
        while self._buffered and self._buffered[0][0] < cutoff:
            self._buffered.popleft()

    async def _maybe_replay(self) -> None:
        if self._ended or not self._buffered:
            return
        try:
            if self._is_muted():
                return
        except Exception as exc:
            logger.warning(f"Muted-speech buffer could not read mute state: {exc}")
            return

        self._drop_stale(time.monotonic())
        text = self.buffered_text
        self._discard()
        if not text:
            return

        run_llm = True
        if self._suppress_generation is not None:
            try:
                run_llm = not self._suppress_generation()
            except Exception as exc:
                logger.warning(
                    f"Muted-speech buffer could not read engine state: {exc}"
                )

        # Pushing can start a generation before it returns. Sample the count
        # first so that generation satisfies the watchdog.
        baseline = self._replay_generation_baseline()
        logger.info(f"Replaying muted caller speech (run_llm={run_llm})")
        await self.push_frame(
            LLMMessagesAppendFrame(
                [{"role": "user", "content": f"{REPLAY_PREFIX}{text}"}],
                run_llm=run_llm,
            ),
            FrameDirection.DOWNSTREAM,
        )

        self._schedule_replay_check(baseline)

        if self._on_replay is not None:
            try:
                await self._on_replay(text)
            except Exception as exc:
                logger.error(f"Muted-speech replay callback failed: {exc}")

    def _cancel_replay_check(self) -> None:
        task = self._replay_check_task
        self._replay_check_task = None
        if task is not None and not task.done():
            task.cancel()

    def _replay_generation_baseline(self) -> Optional[int]:
        if self._generation_count is None:
            return None
        try:
            return self._generation_count()
        except Exception as exc:
            logger.warning(
                f"Muted-speech buffer could not read generation count: {exc}"
            )
            return None

    def _schedule_replay_check(self, baseline: Optional[int]) -> None:
        if baseline is None or self._ended:
            return
        self._cancel_replay_check()
        self._replay_check_task = asyncio.create_task(
            self._force_run_if_no_generation(baseline)
        )

    async def _force_run_if_no_generation(self, baseline: int) -> None:
        """Run the LLM if the replayed message never led to a generation."""
        try:
            await asyncio.sleep(self._replay_generation_timeout)
            if self._ended or self._generation_count() > baseline:
                return
            logger.warning("Replay generation never started; forcing LLM run")
            await self.push_frame(
                LLMMessagesAppendFrame([], run_llm=True), FrameDirection.DOWNSTREAM
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(f"Replay generation check failed: {exc}")
