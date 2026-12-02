# Pipecat Evals

The first eval is `interview_smoke.yaml`: a real audio-mode conversation with
the same speech services the app uses.

## Run it

Start the agent with the eval transport:

```bash
uv run bot.py
```

It listens on `ws://localhost:7860/ws`. In another terminal:

```bash
./evals/run.sh run evals/interview_smoke.yaml -v
```

Use the script rather than the `pipecat` console command: `python -m
pipecat.evals` keeps the repo root importable, so the `eval_support.*`
factories resolve.

## What the first eval checks

1. The agent speaks first, greets the candidate, and asks an interview question.
2. The candidate's synthesized answer is transcribed by the app's Flux STT.
3. The agent's spoken reply is captured, transcribed by Deepgram, and judged to
   acknowledge the introduction and ask a relevant next question.

## Services

| Role | Service | Configuration |
|---|---|---|
| Candidate voice | ElevenLabs HTTP TTS | `EVAL_CANDIDATE_VOICE_ID`, else `ELEVENLABS_VOICE_ID` |
| Agent reply transcription | Deepgram segmented STT | `DEEPGRAM_API_KEY` |
| Judge | OpenAI | `EVAL_JUDGE_MODEL`, else `gpt-6-luna` |

This costs a small amount per run and takes about 20 seconds. Later scenarios
can add scripted pauses, barge-ins, noise assets and accents on the same
harness.
