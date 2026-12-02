# TPRecruiter

A five-minute voice interview practice app for entry-level candidates. The
candidate opens a link on their phone, agrees to the recording notice, and talks
to an AI interviewer. After the call they get feedback on fluency, pace and
grammar, with two or three tips quoted from what they said.

This repo currently contains the **voice interview pipeline**. The FastHTML
client, scoring and feedback page come next.

## Stack

- **Pipecat** — pipeline, turn-taking, interruptions, context aggregation
- **Daily** — WebRTC transport (browser audio in/out)
- **Deepgram Flux** — streaming STT with model-native end-of-turn detection
- **ElevenLabs** — streaming TTS
- **OpenAI `gpt-6-luna`** — interviewer LLM, reasoning effort `none` for latency
- **Pipecat backchannel detector** — local 734k-param ONNX model that keeps the
  bot talking through "mm-hmm" and yields to "wait"

## Setup

```bash
uv sync
cp .env.example .env
# fill in the keys
uv run bot.py --transport daily
```

`bot.py` uses Pipecat's runner, which creates a Daily room and prints the URL to
open. To use an existing room, set `DAILY_ROOM_URL` and `DAILY_TOKEN`.

The Pipecat init skill is a local development aid, not a runtime dependency, and
is git-ignored. Reinstall it with:

```bash
npx skills add pipecat-ai/skills --skill init
```

## What the pipeline does

```text
Daily input -> Flux STT (+ backchannel gate) -> user aggregator
            -> LLM -> ElevenLabs TTS -> Daily output
            -> assistant aggregator
```

- Flux detects the end of a turn. `FilterIncompleteUserTurnStrategies` adds a
  cheap LLM check so a thinking pause is not mistaken for a finished answer.
- The backchannel detector holds a turn Flux proposes while the bot is speaking
  until it decides whether the candidate is backchanneling or taking the floor.
  Backchannels never reach the LLM context.
- Interruptions, barge-in, context truncation and resampling are Pipecat
  components. The only custom logic is the interview prompt and the 5-minute
  timer.

## Recording

Sessions use Daily cloud-audio-only recording. The session server enables it
when it creates the room and candidate token:

```json
{
  "enable_recording": "cloud-audio-only",
  "start_cloud_recording": true
}
```

Recording is a separate consent from processing. The recording is the mixed
call; a clean candidate WAV for scoring will come from the worker later.

## Configuration

| Variable | Purpose |
|---|---|
| `DAILY_API_KEY` | Creates the Daily room and token |
| `DEEPGRAM_API_KEY` | Flux STT |
| `ELEVENLABS_API_KEY` / `ELEVENLABS_VOICE_ID` | Interviewer voice |
| `OPENAI_API_KEY` / `OPENAI_MODEL` | Interviewer LLM, default `gpt-6-luna` |
| `SESSION_SECONDS` | Interview length, default 300 |

## Third-party code

`backchannel/` is copied from
[`pipecat-ai/realtime-context-standard-demo`](https://github.com/pipecat-ai/realtime-context-standard-demo)
(BSD-2-Clause). It wraps the
[`pipecat-ai/backchannel-detector`](https://huggingface.co/pipecat-ai/backchannel-detector)
model. See `backchannel/README.md` and `THIRD_PARTY_NOTICES.md`.

## Not built yet

- FastHTML landing, consent and call page with the orb UI
- Session creation/token endpoint and one worker per session
- JSONL event logging and Daily cloud recording
- Post-call scoring, feedback page and retry
- Accent fairness eval
