"""Per-call usage collection and cost estimation.

Pipecat already measures the billable units used by each service, so this module
only has to sum them and apply a price. Prices are list prices and can be
overridden from the environment when a provider changes its rate card.
"""

import json
import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from loguru import logger
from pipecat.frames.frames import MetricsFrame
from pipecat.metrics.metrics import (
    LLMUsageMetricsData,
    STTUsageMetricsData,
    TTSUsageMetricsData,
)
from pipecat.observers.base_observer import BaseObserver, FramePushed

from transcript import CallRecord


def _price(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        logger.warning(f"Ignoring invalid {name}; using {default}")
        return default


@dataclass(frozen=True)
class Pricing:
    """List prices in USD, read from the environment once per call."""

    # gpt-6-luna standard tier, per million tokens.
    llm_input: float = 0.10
    llm_cached_input: float = 0.01
    llm_cache_write: float = 0.125
    llm_output: float = 0.50
    # ElevenLabs Flash v2.5, per 1,000 characters.
    tts_characters: float = 0.05
    # Deepgram Flux streaming, per minute.
    stt_minute: float = 0.0065
    # Daily audio-only, per participant-minute, and audio-only recording.
    daily_participant_minute: float = 0.00099
    daily_participants: int = 2
    recording_minute: float = 0.005
    # GPT-Live voice, per minute (active / standby).
    live_active_minute: float = 0.05

    @classmethod
    def from_env(cls) -> "Pricing":
        return cls(
            llm_input=_price("LLM_INPUT_PER_MTOK", cls.llm_input),
            llm_cached_input=_price("LLM_CACHED_INPUT_PER_MTOK", cls.llm_cached_input),
            llm_cache_write=_price("LLM_CACHE_WRITE_PER_MTOK", cls.llm_cache_write),
            llm_output=_price("LLM_OUTPUT_PER_MTOK", cls.llm_output),
            tts_characters=_price("TTS_PER_1K_CHARS", cls.tts_characters),
            stt_minute=_price("STT_PER_MINUTE", cls.stt_minute),
            daily_participant_minute=_price(
                "DAILY_AUDIO_PER_PARTICIPANT_MINUTE", cls.daily_participant_minute
            ),
            daily_participants=int(_price("DAILY_PARTICIPANTS", cls.daily_participants)),
            recording_minute=_price("RECORDING_PER_MINUTE", cls.recording_minute),
            live_active_minute=_price(
                "LIVE_ACTIVE_PER_MINUTE", cls.live_active_minute
            ),
        )


class UsageObserver(BaseObserver):
    """Sum Pipecat's usage metrics into the call record."""

    def __init__(self, record: CallRecord) -> None:
        super().__init__(observe_every_push=False)
        self._record = record

    async def on_push_frame(self, data: FramePushed) -> None:
        frame = data.frame
        if not isinstance(frame, MetricsFrame):
            return

        for item in frame.data:
            if isinstance(item, LLMUsageMetricsData):
                usage = item.value
                self._record.usage.add_llm(
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    cached_tokens=usage.cache_read_input_tokens or 0,
                    cache_write_tokens=usage.cache_creation_input_tokens or 0,
                )
            elif isinstance(item, TTSUsageMetricsData):
                self._record.usage.tts_characters += max(0, int(item.value))
            elif isinstance(item, STTUsageMetricsData):
                self._record.usage.stt_seconds += max(0.0, item.value.audio_seconds)


def _token_cost(usage, pricing: Pricing) -> float:
    """Price one token bucket, allowing for gross OpenAI prompt counts.

    OpenAI reports ``prompt_tokens`` inclusive of cache reads and writes, while
    other providers report it net. The call sites here are all OpenAI, so split
    the prompt into uncached, cached and cache-write buckets.
    """
    prompt = max(0, usage.llm_prompt_tokens)
    cached = min(max(0, usage.llm_cached_tokens), prompt)
    cache_write = min(max(0, usage.llm_cache_write_tokens), prompt - cached)
    uncached = max(0, prompt - cached - cache_write)
    return (
        uncached * pricing.llm_input
        + cached * pricing.llm_cached_input
        + cache_write * pricing.llm_cache_write
        + max(0, usage.llm_completion_tokens) * pricing.llm_output
    ) / 1_000_000


def compute_cost(record: CallRecord, mode: str = "cascade") -> dict:
    """Return a per-service breakdown for one finished call."""
    pricing = Pricing.from_env()
    duration = record.metadata()["duration_seconds"]
    minutes = duration / 60

    llm = _token_cost(record.usage, pricing)
    scoring = _token_cost(record.scoring, pricing)
    tts = record.usage.tts_characters / 1_000 * pricing.tts_characters
    # Flux streams the whole call, including silence. If the service did not
    # report usage, the call duration is the closest honest estimate.
    stt_seconds = record.usage.stt_seconds or duration
    stt = stt_seconds / 60 * pricing.stt_minute
    daily = minutes * pricing.daily_participant_minute * pricing.daily_participants
    recording = minutes * pricing.recording_minute
    # The live model bills active voice time per minute. This call is treated
    # as active for its whole duration; there is no reliable standby signal.
    live = minutes * pricing.live_active_minute if mode == "live" else 0.0

    total = llm + scoring + tts + stt + daily + recording + live
    return {
        "mode": mode,
        "duration_seconds": round(duration, 1),
        "llm_usd": round(llm, 6),
        "scoring_usd": round(scoring, 6),
        "tts_usd": round(tts, 6),
        "stt_usd": round(stt, 6),
        "daily_usd": round(daily, 6),
        "recording_usd": round(recording, 6),
        "live_usd": round(live, 6),
        "total_usd": round(total, 6),
    }


def log_call_cost(
    record: CallRecord, mode: str = "cascade", session_id: str = ""
) -> dict:
    """Log a call's cost to the session log and the shared JSONL ledger."""
    cost = compute_cost(record, mode)
    logger.info(
        "CALL COST | "
        f"mode={cost['mode']} duration={cost['duration_seconds']}s "
        f"total=${cost['total_usd']:.4f} "
        f"(llm=${cost['llm_usd']:.4f} scoring=${cost['scoring_usd']:.4f} "
        f"tts=${cost['tts_usd']:.4f} stt=${cost['stt_usd']:.4f} "
        f"daily=${cost['daily_usd']:.4f} recording=${cost['recording_usd']:.4f} "
        f"live=${cost['live_usd']:.4f})"
    )

    entry = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "session_id": session_id,
        **cost,
        "usage": asdict(record.usage),
        "scoring_usage": asdict(record.scoring),
    }
    path = Path(os.getenv("COST_LOG_PATH", "logs/costs.jsonl"))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as ledger:
            ledger.write(json.dumps(entry, separators=(",", ":")) + "\n")
    except OSError as error:
        logger.warning(f"Could not write {path}: {error}")

    record.cost = cost
    return cost
