"""Observers that write timing and transcript data to the session log."""

import asyncio
import time

from loguru import logger
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TranscriptionFrame,
)
from pipecat.observers.base_observer import BaseObserver, FramePushed

from transcript import CallRecord


class CandidateTranscriptObserver(BaseObserver):
    """Log each final candidate transcript as one line.

    The live model pushes the final transcript of a candidate turn as a
    ``TranscriptionFrame``. There is no STT service in that pipeline for
    Pipecat's ``TranscriptionLogObserver`` to watch, so this observes the frame
    directly.
    """

    def __init__(self, record: CallRecord | None = None) -> None:
        super().__init__(observe_every_push=False)
        self._record = record

    async def on_push_frame(self, data: FramePushed) -> None:
        frame = data.frame
        if isinstance(frame, TranscriptionFrame):
            text = " ".join(frame.text.split())
            if text:
                logger.info(f"[candidate] {text}")
                if self._record:
                    self._record.add_candidate(text, frame.result)


class CallTranscriptObserver(BaseObserver):
    """Record both sides of a cascaded call for post-call scoring."""

    def __init__(self, record: CallRecord) -> None:
        super().__init__(observe_every_push=False)
        self._record = record
        self._reply: list[str] = []

    async def on_push_frame(self, data: FramePushed) -> None:
        frame = data.frame

        if isinstance(frame, TranscriptionFrame):
            self._record.add_candidate(frame.text, frame.result)
        elif isinstance(frame, LLMFullResponseStartFrame):
            self._reply = []
        elif isinstance(frame, LLMTextFrame):
            self._reply.append(frame.text)
        elif isinstance(frame, LLMFullResponseEndFrame):
            self._record.add_interviewer("".join(self._reply))
            self._reply = []


class BotStoppedObserver(BaseObserver):
    """Track whether the bot is currently speaking."""

    def __init__(self) -> None:
        super().__init__(observe_every_push=False)
        self.stopped = asyncio.Event()
        self.stopped.set()

    async def on_push_frame(self, data: FramePushed) -> None:
        if isinstance(data.frame, BotStartedSpeakingFrame):
            self.stopped.clear()
        elif isinstance(data.frame, BotStoppedSpeakingFrame):
            self.stopped.set()


class TranscriptTimingObserver(BaseObserver):
    """Log the last word's end and the true last-word-to-bot latency.

    Flux's final ``TranscriptionFrame`` carries the word timings and the end of
    the audio window it transcribed. The gap between the last word and the end
    of that window is the end-of-turn wait; adding it to the time until the bot
    speaks gives the candidate-perceived response latency, with no VAD needed.
    """

    def __init__(self) -> None:
        super().__init__(observe_every_push=False)
        self._last_word_at: float | None = None
        self._eot_wait: float = 0.0

    async def on_push_frame(self, data: FramePushed) -> None:
        frame = data.frame

        if isinstance(frame, TranscriptionFrame) and frame.finalized:
            result = frame.result or {}
            words = result.get("words") or []
            if not words:
                return

            last = words[-1]
            word_end = last.get("end")
            window_end = result.get("audio_window_end")
            if not isinstance(word_end, (int, float)) or not isinstance(
                window_end, (int, float)
            ):
                return

            # The transcript arrives just after Flux closes the audio window.
            # Move back by the trailing silence to land on the last word.
            self._eot_wait = max(0.0, window_end - word_end)
            self._last_word_at = time.time() - self._eot_wait
            logger.info(
                f"END OF TURN | last_word={last.get('word')!r} "
                f"trailing_silence={self._eot_wait:.3f}s"
            )

        elif isinstance(frame, BotStartedSpeakingFrame) and self._last_word_at is not None:
            latency = time.time() - self._last_word_at
            logger.info(
                f"TURN LATENCY | last_word_to_bot={latency:.3f}s "
                f"(eot_wait={self._eot_wait:.3f}s)"
            )
            self._last_word_at = None
