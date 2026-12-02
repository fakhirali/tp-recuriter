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

## Recordings and history

`run.sh` records every `run` by default and puts each invocation in its own
timestamped folder:

```text
recordings/evals/20261203-012345/
  interview_smoke__greeting_and_intro.wav
logs/evals/20261203-012345/
  run.log
  interview_smoke__greeting_and_intro.eval.log
```

The WAV is the conversation audio, with the candidate and Chris mixed. The
files are ignored by git, so they stay local and accumulate across runs. Set
`EVAL_RECORD_DIR` or `EVAL_LOGS_DIR` to change the roots, or pass
`--record-dir` / `--logs-dir` explicitly.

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
