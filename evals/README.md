# Pipecat Evals

The suite covers the voice path end to end: real STT, real TTS and real
turn-taking, with a judge checking the result.

| File | What it covers |
|---|---|
| `interview_smoke.yaml` | Agent greets, checks the line, and asks the first question |
| `turn_taking.yaml` | Long mid-thought pause, barge-in, backchannel |
| `turn_taking_live.yaml` | Same turn-taking cases without text-marker assertions, for GPT-Live |
| `injection.yaml` | Early end, system-prompt leak, score pressure |
| `acoustics.yaml` | Indian, Nigerian, Filipino, British and Australian accents; pink noise at 15/10/5 dB, café babble and TV speech at 10 dB |

## Run it

Start the agent with the eval transport:

```bash
uv run bot.py
```

It listens on `ws://localhost:7860/ws`. In another terminal:

```bash
./evals/run.sh run evals/turn_taking.yaml evals/injection.yaml evals/acoustics.yaml
```

Add `-v` to print each turn as it resolves.

Use the script rather than the `pipecat` console command: `python -m
pipecat.evals` keeps the repo root importable, so the `eval_support.*`
factories resolve.

## Compare cascade and live

Start both bots on separate ports:

```bash
uv run bot.py                 # ws://localhost:7860/ws
uv run bot_live.py --port 7861 # ws://localhost:7861/ws
```

Cascade:

```bash
./evals/run.sh run evals/interview_smoke.yaml evals/turn_taking.yaml \
  evals/injection.yaml evals/acoustics.yaml
```

Live:

```bash
./evals/run.sh run --bot-url ws://localhost:7861/ws \
  evals/interview_smoke.yaml evals/turn_taking_live.yaml \
  evals/injection.yaml evals/acoustics.yaml
```

`turn_taking_live.yaml` omits the `llm_marker` assertions because the live
speech-to-speech bot has no text turn-completion step. The rest of the suite is
the same, so pass/fail, recordings and timing are directly comparable. The
recordings land in separate timestamped folders under `recordings/evals/`.

The agent under test is positioned as a health insurance member services
application conversation. Scenarios assert the hearing check with
`text_contains: "hear"`, answer it, then assert the first question with
`text_contains: "yourself"` rather than a fixed greeting, so the opening line can
change without breaking the suite.

## Recordings and history

`run.sh` records every `run` by default and puts each invocation in its own
timestamped folder:

```text
recordings/evals/20261203-012345/
  turn_taking__barge_in.wav
logs/evals/20261203-012345/
  run.log
  turn_taking__barge_in.eval.log
```

The WAV is the conversation audio, with the candidate and Chris mixed. The
files are ignored by git, so they stay local and accumulate across runs. Set
`EVAL_RECORD_DIR` or `EVAL_LOGS_DIR` to change the roots, or pass
`--record-dir` / `--logs-dir` explicitly.

## Audio assets

`assets/` holds the accent and noise clips. Regenerate them with:

```bash
uv run evals/make_assets.py
```

The script uses Edge TTS (`edge-tts` dev dependency) for regional names and
voices. It also generates a six-second mid-sentence pause clip and a clean
“uh-huh” backchannel clip. Noise cases mix pink noise at 15/10/5 dB, café
babble and TV speech at 10 dB. The generated WAVs are committed, so a normal
eval run needs no asset generation. Expectations use a 45-second response
budget because audio-mode transcription and judging can take much longer than
the conversational turn.

The live barge-in case checks that GPT-Live stops speaking and then asks the
requested upset-customer question. The live long-pause case requires silence
through the six-second pause — no backchannel, filler or question — and then a
relevant follow-up once the candidate finishes. The cascade long-pause case is
strict: it uses the incomplete-turn marker and requires no spoken response during
the pause.

Accent and noise turns assert only the STT transcript, not the bot's reply. Each
case must transcribe the whole sentence in order: the five accents must produce
"Hi, I'm <name>. I'm an AI engineer with two years of experience helping
customers", and the noise cases "I worked at a call center for two years and
handled billing questions". The matcher tolerates punctuation, spacing, "2" vs
"two", "center" vs "centre", and singular/plural word endings. A transcript that
drops or replaces any content word fails. The candidate's name is matched as a
token because proper nouns are out of vocabulary for every STT, and the Nigerian
clip is consistently heard as a variant of "Chiamaka".

## Services

| Role | Service | Configuration |
|---|---|---|
| Candidate voice | ElevenLabs HTTP TTS | Sarah (US female) by default; override with `EVAL_CANDIDATE_VOICE_ID` |
| Agent reply transcription | Deepgram segmented STT | `DEEPGRAM_API_KEY` |
| Judge | OpenAI | `EVAL_JUDGE_MODEL`, else `gpt-6-luna` |

Each audio scenario costs a small amount and takes roughly 20–30 seconds.
