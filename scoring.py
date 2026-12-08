"""Score a customer service application conversation from its transcript and timing metadata."""

import json
import os

from loguru import logger
from openai import AsyncOpenAI
from pydantic import BaseModel, Field

from transcript import CallRecord

SYSTEM = """You are an English speaking coach for entry-level candidates applying for a customer
service representative role at a health insurance company. The candidate may speak English with a Filipino,
Indian, Latin American or other accent.
Accent is not an error. Never lower a score because of accent, vowel quality, rhythm or
th/v/w substitutions when the candidate is understandable.

Score only what the transcript and timing metadata support. Every note must cite the
relevant measured number when one exists; do not invent numbers.

Rubric:
- Fluency: flow, fillers, false starts, long pauses. Use filler_count,
  filler_rate_per_minute, long_pause_count and longest_pause_seconds. Anchor the
  score to the measured rate: under 2 fillers/min with no long pauses is 8-10;
  2-4 or one long pause is 6-7; 5-8 or two long pauses is 4-5; above 8 or three
  or more long pauses is 1-3.
- Clarity: how easily a listener understood the answer, not how native it sounded.
  Never penalise accent. Use only words or phrases that were genuinely hard to follow.
  Speech recognition is imperfect: do not penalise a nonsense phrase, a misheard name,
  or a word that does not fit the sentence when the rest of the answer is clear. Do not
  quote a likely transcription error as an example of unclear speech. Fully understandable
  is 8-10; a few unclear words 6-7; hard to follow in places 4-5.
- Pace is computed separately from words_per_minute. 110-160 is a comfortable band;
  the app applies that range and reports good, a little slow/fast, or too slow/fast.
- Grammar: tense, articles, prepositions and word order that affect meaning. Ignore
  disfluencies and likely speech-recognition artefacts. No meaning-changing errors
  8-10; occasional slips 6-7; frequent errors that obscure meaning 4-5.

Give 2 or 3 tips. Each tip must quote the candidate's exact words. Prefer one concrete
change per tip. Do not invent examples. If a phrase looks garbled or like a speech
recognition error, choose a different, clearly heard quote; if there is no reliable
quote, omit the tip. If there is too little candidate speech, say so in the summary
and return no tips.

The measured metadata is authoritative. Fluency notes should cite filler_count and
long_pause_count; clarity notes should quote the hard-to-follow words; grammar notes
should quote a concrete example.
"""


class ScoreDetail(BaseModel):
    score: float = Field(ge=0, le=10, description="A score from 0 to 10.")
    note: str = Field(description="One sentence explaining the score.")


class Tip(BaseModel):
    title: str = Field(description="A short action, e.g. 'Slow down on numbers'.")
    detail: str = Field(description="One or two sentences explaining what to change.")
    quote: str = Field(description="Exact words from the candidate that illustrate it.")


class InterviewFeedback(BaseModel):
    summary: str = Field(description="Two short sentences summarising the conversation.")
    fluency: ScoreDetail
    clarity: ScoreDetail
    pace: ScoreDetail
    grammar: ScoreDetail
    tips: list[Tip] = Field(description="Two or three concrete tips.")


LABELS = {
    "fluency": "Fluency",
    "clarity": "Clarity",
    "pace": "Pace",
    "grammar": "Grammar",
}


def _fallback(message: str) -> dict:
    return {
        "summary": message,
        "scores": [],
        "measurements": {},
        "pace_label": "",
        "pace_range": "110–160 wpm",
        "tips": [
            {
                "title": "Try again",
                "detail": "Answer at least two questions so there is enough speech to score.",
                "quote": "",
            }
        ],
    }


def _pace_detail(words_per_minute: float, timing_source: str) -> dict:
    """Turn the measured speaking rate into a fixed, explainable pace result."""
    wpm = max(0.0, float(words_per_minute))
    if wpm <= 0:
        return {
            "score": 0.0,
            "label": "not measured",
            "note": "We could not measure a speaking rate from this call.",
        }
    if wpm < 90:
        label, score = "too slow", 3.0
    elif wpm < 110:
        label, score = "a little slow", 6.0
    elif wpm <= 160:
        label, score = "good", 9.0
    elif wpm <= 180:
        label, score = "a little fast", 6.0
    else:
        label, score = "too fast", 3.0
    source = (
        "estimated from call duration"
        if timing_source == "call_duration"
        else "measured from speech"
    )
    return {
        "score": score,
        "label": label,
        "note": (
            f"{wpm:.0f} words per minute — {label}; "
            f"the comfortable range is 110–160 wpm ({source})."
        ),
    }


def _fluency_detail(detail: ScoreDetail, metadata: dict) -> dict:
    """Cap the model's fluency score with the measured disfluency numbers.

    The model sees the same numbers, but a cap stops a generous score when the
    transcript shows heavy fillers or several long pauses. Short calls are left
    alone because a handful of words cannot support a rate.
    """
    model_score = max(0.0, min(10.0, float(detail.score)))
    note = detail.note.strip()
    if int(metadata.get("candidate_words") or 0) < 40:
        return {"score": round(model_score, 1), "note": note}

    rate = float(metadata.get("filler_rate_per_minute") or 0)
    pauses = int(metadata.get("long_pause_count") or 0)
    cap = 10.0
    if rate >= 8:
        cap = min(cap, 4.0)
    elif rate >= 5:
        cap = min(cap, 5.0)
    elif rate >= 3:
        cap = min(cap, 7.0)
    if pauses >= 4:
        cap = min(cap, 5.0)
    elif pauses >= 2:
        cap = min(cap, 7.0)

    score = min(model_score, cap)
    if score < model_score:
        note = (
            f"{note} Measured: {metadata.get('filler_count', 0)} fillers "
            f"({rate:g}/min) and {pauses} long pause(s) inside answers."
        ).strip()
    return {"score": round(score, 1), "note": note}


def _to_dict(feedback: InterviewFeedback, metadata: dict) -> dict:
    pace = _pace_detail(
        metadata.get("words_per_minute", 0), metadata.get("timing_source", "")
    )
    fluency = _fluency_detail(feedback.fluency, metadata)
    scores = []
    for key, label in LABELS.items():
        if key == "pace":
            score, note = pace["score"], pace["note"]
        elif key == "fluency":
            score, note = fluency["score"], fluency["note"]
        else:
            detail = getattr(feedback, key)
            score = round(max(0.0, min(10.0, float(detail.score))), 1)
            note = detail.note.strip()
        scores.append({"key": key, "label": label, "score": score, "note": note})
    return {
        "summary": feedback.summary.strip(),
        "scores": scores,
        "measurements": {
            "words_per_minute": metadata.get("words_per_minute"),
            "candidate_words": metadata.get("candidate_words"),
            "candidate_speech_seconds": metadata.get("candidate_speech_seconds"),
            "filler_count": metadata.get("filler_count"),
            "filler_rate_per_minute": metadata.get("filler_rate_per_minute"),
            "long_pause_count": metadata.get("long_pause_count"),
            "longest_pause_seconds": metadata.get("longest_pause_seconds"),
            "timing_source": metadata.get("timing_source"),
        },
        "pace_label": pace["label"],
        "pace_range": "110–160 wpm",
        "tips": [
            {
                "title": tip.title.strip(),
                "detail": tip.detail.strip(),
                "quote": tip.quote.strip(),
            }
            for tip in feedback.tips[:3]
        ],
    }


async def score_interview(record: CallRecord) -> dict:
    metadata = record.metadata()
    if metadata["candidate_words"] < 8:
        return _fallback("We did not hear enough spoken English to score this application conversation.")

    client = AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"])
    payload = {
        "transcript": record.transcript(),
        "metadata": metadata,
    }

    try:
        completion = await client.chat.completions.parse(
            model=os.getenv("SCORING_MODEL", "gpt-6-luna"),
            messages=[
                {"role": "system", "content": SYSTEM},
                {
                    "role": "user",
                    "content": "Score this customer service application conversation. Use only this evidence:\n"
                    + json.dumps(payload, ensure_ascii=False),
                },
            ],
            response_format=InterviewFeedback,
            reasoning_effort="medium",
            max_completion_tokens=2000,
        )
        feedback = completion.choices[0].message.parsed
        if feedback is None:
            return _fallback("We could not produce reliable scores for this conversation.")
        if usage := completion.usage:
            details = getattr(usage, "prompt_tokens_details", None)
            record.scoring.add_llm(
                prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens,
                cached_tokens=(getattr(details, "cached_tokens", 0) or 0)
                if details
                else 0,
            )
        return _to_dict(feedback, metadata)
    except Exception as error:
        logger.opt(exception=error).warning("Application scoring failed")
        return _fallback("We could not score this conversation automatically. Please try again.")
