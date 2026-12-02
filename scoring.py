"""Score a practice call from its transcript and timing metadata."""

import json
import os

from loguru import logger
from openai import AsyncOpenAI
from pydantic import BaseModel, Field

from transcript import CallRecord

SYSTEM = """You are an English speaking coach for entry-level job candidates.
The candidate may speak English with a Filipino, Indian, Latin American or other accent.
Accent is not an error. Never lower a score because of accent, vowel quality, rhythm or
th/v/w substitutions when the candidate is understandable.

Score only what the transcript and timing metadata support.

Rubric:
- Fluency: flow, fillers, false starts, long pauses. Use filler_count,
  filler_rate_per_minute, long_pause_count and longest_pause_seconds.
- Clarity: how easily a listener understood the answer, not how native it sounded.
  Never penalise accent. Use only words or phrases that were genuinely hard to follow.
- Pace: words_per_minute. 110-160 is a comfortable band. Penalise only extremes or
  choppiness.
- Grammar: tense, articles, prepositions and word order that affect meaning. Ignore
  disfluencies and likely speech-recognition artefacts.

Give 2 or 3 tips. Each tip must quote the candidate's exact words. Prefer one concrete
change per tip. Do not invent examples. If there is too little candidate speech, say so
in the summary and return no tips.
"""


class ScoreDetail(BaseModel):
    score: float = Field(ge=0, le=10, description="A score from 0 to 10.")
    note: str = Field(description="One sentence explaining the score.")


class Tip(BaseModel):
    title: str = Field(description="A short action, e.g. 'Slow down on numbers'.")
    detail: str = Field(description="One or two sentences explaining what to change.")
    quote: str = Field(description="Exact words from the candidate that illustrate it.")


class InterviewFeedback(BaseModel):
    summary: str = Field(description="Two short sentences summarising the interview.")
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
        "tips": [
            {
                "title": "Try again",
                "detail": "Answer at least two questions so there is enough speech to score.",
                "quote": "",
            }
        ],
    }


def _to_dict(feedback: InterviewFeedback) -> dict:
    scores = []
    for key, label in LABELS.items():
        detail = getattr(feedback, key)
        scores.append(
            {
                "key": key,
                "label": label,
                "score": round(float(detail.score), 1),
                "note": detail.note.strip(),
            }
        )
    return {
        "summary": feedback.summary.strip(),
        "scores": scores,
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
        return _fallback("We did not hear enough spoken English to score this practice.")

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
                    "content": "Score this practice interview. Use only this evidence:\n"
                    + json.dumps(payload, ensure_ascii=False),
                },
            ],
            response_format=InterviewFeedback,
            reasoning_effort="medium",
            max_completion_tokens=2000,
        )
        feedback = completion.choices[0].message.parsed
        if feedback is None:
            return _fallback("We could not produce reliable scores for this call.")
        if usage := completion.usage:
            details = getattr(usage, "prompt_tokens_details", None)
            record.scoring.add_llm(
                prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens,
                cached_tokens=(getattr(details, "cached_tokens", 0) or 0)
                if details
                else 0,
            )
        return _to_dict(feedback)
    except Exception as error:
        logger.opt(exception=error).warning("Interview scoring failed")
        return _fallback("We could not score this call automatically. Please try again.")
