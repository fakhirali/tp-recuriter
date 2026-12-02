"""Observers that write timing data to the session log."""

import time

from loguru import logger
from pipecat.frames.frames import BotStartedSpeakingFrame, TranscriptionFrame
from pipecat.observers.base_observer import BaseObserver, FramePushed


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
