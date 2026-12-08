"""A structured record of one practice call, used for post-call scoring."""

import re
import time
from dataclasses import dataclass, field

TURN_MARKERS = re.compile(r"[●◐○]")
FILLERS = re.compile(r"\b(um|uh|erm|hmm|mm|mhm)\b", re.IGNORECASE)
# Consecutive turns from the same speaker closer than this are one turn: the
# live model and the STT both emit a sentence in pieces sometimes.
MERGE_WINDOW_SECONDS = 3.0


@dataclass
class Turn:
    role: str
    text: str
    at: float
    words: list[dict] = field(default_factory=list)


@dataclass
class Usage:
    """Billable units for one part of a call."""

    llm_prompt_tokens: int = 0
    llm_completion_tokens: int = 0
    llm_cached_tokens: int = 0
    llm_cache_write_tokens: int = 0
    tts_characters: int = 0
    stt_seconds: float = 0.0

    def add_llm(
        self,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cached_tokens: int = 0,
        cache_write_tokens: int = 0,
    ) -> None:
        self.llm_prompt_tokens += max(0, int(prompt_tokens or 0))
        self.llm_completion_tokens += max(0, int(completion_tokens or 0))
        self.llm_cached_tokens += max(0, int(cached_tokens or 0))
        self.llm_cache_write_tokens += max(0, int(cache_write_tokens or 0))


@dataclass
class CallRecord:
    started_at: float = field(default_factory=time.time)
    ended_at: float | None = None
    turns: list[Turn] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    scoring: Usage = field(default_factory=Usage)
    cost: dict = field(default_factory=dict)
    response_latencies: list[float] = field(default_factory=list)

    def _clean(self, text: str) -> str:
        return " ".join(TURN_MARKERS.sub(" ", text).split())

    def _add(self, role: str, text: str, words: list[dict] | None = None) -> None:
        text = self._clean(text)
        if not text:
            return
        now = time.time()
        if self.turns:
            previous = self.turns[-1]
            if (
                previous.role == role
                and now - previous.at <= MERGE_WINDOW_SECONDS
                and not previous.text.endswith((".", "?", "!"))
            ):
                # A speaker's turn split into pieces is still one turn.
                previous.text = f"{previous.text} {text}".strip()
                previous.at = now
                if words:
                    previous.words.extend(words)
                return
        self.turns.append(Turn(role, text, now, words or []))

    def add_candidate(self, text: str, result: dict | None = None) -> None:
        words = []
        for word in (result or {}).get("words") or []:
            if (
                isinstance(word, dict)
                and isinstance(word.get("start"), (int, float))
                and isinstance(word.get("end"), (int, float))
            ):
                words.append(word)
        self._add("candidate", text, words)

    def add_interviewer(self, text: str) -> None:
        self._add("interviewer", text)

    def add_response_latency(self, seconds: float) -> None:
        """Record one user-stop-to-bot-start latency measurement."""
        if seconds >= 0:
            self.response_latencies.append(round(float(seconds), 3))

    def finish(self) -> None:
        if self.ended_at is None:
            self.ended_at = time.time()

    @property
    def candidate_turns(self) -> list[Turn]:
        return [turn for turn in self.turns if turn.role == "candidate"]

    def transcript(self) -> str:
        return "\n".join(
            f"{turn.role}: {turn.text}" for turn in self.turns if turn.text.strip()
        )

    def metadata(self) -> dict:
        candidate = self.candidate_turns
        words = sum(len(turn.text.split()) for turn in candidate)
        duration = max(0.0, (self.ended_at or time.time()) - self.started_at)

        speech_seconds = 0.0
        gaps: list[float] = []
        for turn in candidate:
            if not turn.words:
                continue
            speech_seconds += max(0.0, turn.words[-1]["end"] - turn.words[0]["start"])
            for previous, current in zip(turn.words, turn.words[1:]):
                gap = current["start"] - previous["end"]
                # A breath or a short clause break is normal speech. Only a
                # full second or more reads as a real pause to a listener.
                if gap >= 1.0:
                    gaps.append(gap)

        if speech_seconds > 0:
            words_per_minute = words / (speech_seconds / 60)
            timing_source = "word_timestamps"
        else:
            words_per_minute = words / (duration / 60) if duration else 0.0
            timing_source = "call_duration"

        filler_count = sum(len(FILLERS.findall(turn.text)) for turn in candidate)
        minutes = speech_seconds / 60 if speech_seconds > 0 else duration / 60

        latencies = sorted(self.response_latencies)

        def percentile(value: float) -> float:
            if not latencies:
                return 0.0
            index = min(len(latencies) - 1, max(0, round((value / 100) * (len(latencies) - 1))))
            return latencies[index]

        return {
            "duration_seconds": round(duration, 1),
            "candidate_turns": len(candidate),
            "candidate_words": words,
            "candidate_speech_seconds": round(speech_seconds, 1),
            "words_per_minute": round(words_per_minute, 1),
            "timing_source": timing_source,
            "filler_count": filler_count,
            "filler_rate_per_minute": round(filler_count / minutes, 2) if minutes else 0,
            "long_pause_count": len(gaps),
            "longest_pause_seconds": round(max(gaps), 2) if gaps else 0,
            "response_latency_count": len(latencies),
            "response_latency_p50_seconds": round(percentile(50), 2),
            "response_latency_p95_seconds": round(percentile(95), 2),
            "response_latency_max_seconds": round(max(latencies), 2) if latencies else 0,
            "response_latency_avg_seconds": round(sum(latencies) / len(latencies), 2)
            if latencies
            else 0,
        }
