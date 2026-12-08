# TPRecruiter

A five-minute voice application conversation for an entry-level customer service
representative role at a health insurance company. The candidate opens a link on
their phone, agrees to the recording notice, and talks to Chris, who greets them,
checks that they can hear him, then opens with “We would like to know more about
you regarding the customer service application.” After the call they get feedback
on fluency, clarity, pace and grammar, with two or three tips quoted from what
they said.

Questions are specific to health insurance member services: why this role, a time
they helped someone upset, and how they would explain a denied claim and the next
steps in plain language while protecting member privacy. This repo contains the
**voice application pipeline**, a small FastHTML front end, and post-call
scoring.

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
uv run frontend.py
```

`frontend.py` serves the live speech-to-speech interviewer at `/` and the
cascade at `/cascade`. To run a worker directly, use `uv run bot_live.py
--transport daily` for the default build or `uv run bot.py --transport daily`
for the cascade.

The workers use Pipecat's runner, which creates a Daily room and prints the URL
to open. To use an existing room, set `DAILY_ROOM_URL` and `DAILY_TOKEN`.

### Front end

`frontend.py` is a minimal FastHTML app: a one-screen notice, one button, then a
custom audio-only call screen with an orb, timer, mute and end. Daily renders no
UI, and the call object is created with `videoSource: false`, so no camera is
requested. It creates the room and starts the bot in the same process. Tapping
Start is the consent; there is no checkbox. The live model is the default; the
cascade is available at `/cascade`.

```bash
uv run frontend.py
# or: uv run uvicorn frontend:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000`. FastHTML creates the room, starts the worker, and
shows the call screen. The page polls `/status` and switches to “Practice
complete” when the bot ends the room.

Do not set `DAILY_ROOM_URL` when using this page: it is designed to create and
delete a fresh room per session.

### Live speech-to-speech (default)

`bot_live.py` runs the interview on GPT-Live-1.1 alone: the model does its own
turn-taking, listening and speech, so there is no Deepgram or ElevenLabs hop
between the candidate and the interviewer. This is the default build at `/`.

```bash
uv run bot_live.py --transport daily
```

`OPENAI_LIVE_MODEL` defaults to `gpt-live-1.1` and `OPENAI_LIVE_VOICE` to
`meridian`, a North American masculine voice. `OPENAI_LIVE_STORE=true` keeps
each session for 30 days as a stereo WAV (candidate on the left, interviewer on
the right); storage is off by default, as in the API.

The FastHTML app exposes the live model at `http://localhost:8000/` (and
`/live`); both start `bot_live.py`. The cascade is at `/cascade` and starts the
chained pipeline. The call screen is the same.

Each spoken turn is written to the session log as `[candidate] ...` or
`[chris] ...`, one line per turn, alongside the Pipecat metrics.

The live bot ends the call the same way as `bot.py`: once all four core
questions are covered and at least 1.5 minutes have passed, it says goodbye and
the model hands off to its Responses backend, which calls `end_interview`. The
bot waits for the farewell to finish, then deletes the Daily room so the
candidate is disconnected too. The five-minute timer is the hard maximum; if
the tool is never called, `END_GRACE_SECONDS` ends the call anyway.
`OPENAI_LIVE_BACKEND_MODEL` picks the backend that runs the tool, default
`gpt-6-luna`.

The Pipecat init skill is a local development aid, not a runtime dependency, and
is git-ignored. Reinstall it with:

```bash
npx skills add pipecat-ai/skills --skill init
```

## Cascade pipeline (`/cascade`)

This is the chained build. The default live build replaces the STT, LLM and TTS
steps with one speech-to-speech model and keeps the same prompt, timer and end
path.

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
  components. The only custom logic is the interview prompt, the 1.5-minute
  minimum, the 5-minute maximum and ending the call.
- The interviewer has an `end_interview` tool. Once all four core questions are
  covered and at least 1.5 minutes have passed, it says a short goodbye, calls
  the tool in the same turn, and the tool waits for the farewell to finish
  before deleting the Daily room. That ends the call for the candidate too, not
  just the bot. The tool is server-gated: before 1.5 minutes it returns an
  error instead of ending the call, so a premature or injected tool call
  cannot cut the interview short. If the model says goodbye but forgets the
  tool, the server sees the closing phrase after at least two candidate turns
  and ends the call once the farewell has played.
- At five minutes the timer prompts Chris to wrap up and call the tool, even if
  some questions are unanswered. If he does not, a fallback ends the call after
  `END_GRACE_SECONDS`. A room that no candidate joins is closed after
  `NO_CLIENT_SECONDS`, so an abandoned tab does not run a bot for five minutes.

## Feedback

When the call ends, “See your feedback” opens `/result?session_id=...`. The result
page scores the structured transcript and timing metadata with `SCORING_MODEL`
(default `gpt-6-luna`): Fluency, Clarity, Pace and Grammar, plus two or three
tips with exact quotes. Clarity means how easily a listener understood the
candidate; accent is not scored. Scoring starts as soon as the bot session ends;
the result page reads the cached result, or waits for it with HTMX.

Pace is not left to the model. It is computed from the measured words per minute
and labelled against a fixed band: below 90 is **too slow**, 90–109 **a little
slow**, 110–160 **good**, 161–180 **a little fast**, and above 180 **too fast**.
The score follows the band, and the card shows the label, the measured wpm and
the band. Fluency is capped by the measured disfluency numbers for calls with at
least 40 candidate words: 8+ fillers/min caps it at 4, 5+ at 5, 3+ at 7, and four
or more long pauses cap it at 5 (two or more cap it at 7). The page also lists the
measured inputs behind the scores: words, speech seconds, wpm, fillers and long
pauses. A long pause is a full second or more inside one answer, so a normal
breath or a short clause break is not counted.

“Try again” appears on the feedback partial after results are shown, not on the
post-call screen, so the candidate sees their score before the option to restart.

## Call cost

Each finished call gets a cost estimate from the units Pipecat already reports:
interviewer LLM tokens, scoring tokens, ElevenLabs characters, Deepgram audio
seconds, Daily participant-minutes, Daily audio-only recording and, on the live
build (`/`), GPT-Live voice minutes. The breakdown is written to the session log
as one `CALL COST` line and appended to `logs/costs.jsonl` (override with
`COST_LOG_PATH`).

Prices are USD list prices from `.env.example` and can be overridden per call:

| Variable | Default | Unit |
|---|---|---|
| `LLM_INPUT_PER_MTOK` | 0.10 | per 1M input tokens |
| `LLM_CACHED_INPUT_PER_MTOK` | 0.01 | per 1M cached input tokens |
| `LLM_CACHE_WRITE_PER_MTOK` | 0.125 | per 1M cache-write tokens |
| `LLM_OUTPUT_PER_MTOK` | 0.50 | per 1M output tokens |
| `TTS_PER_1K_CHARS` | 0.05 | per 1,000 characters |
| `STT_PER_MINUTE` | 0.0065 | per minute |
| `DAILY_AUDIO_PER_PARTICIPANT_MINUTE` | 0.00099 | per participant-minute |
| `DAILY_PARTICIPANTS` | 2 | candidate + bot |
| `RECORDING_PER_MINUTE` | 0.005 | audio-only recording |
| `LIVE_ACTIVE_PER_MINUTE` | 0.05 | GPT-Live active minute |

The estimate excludes free tiers, taxes and any provider minimums. Live voice
minutes are treated as active for the whole call because the provider's standby
signal is not exposed here.

## Call viewer

Every finished call is archived to `logs/calls/<session_id>.json` with its
transcript, timing, scores, usage and cost. The private viewer is at:

```
/admin/calls/<ADMIN_TOKEN>
```

Set `ADMIN_TOKEN` to a long random value in `.env`; without it a temporary token
is generated at startup and logged (so the URL changes on restart). The viewer
is not linked from any candidate page, requires the token in the path, returns
404 for a wrong token, and sends `noindex`. It lists every call with date, mode,
room, end-to-end duration, p95 response latency and cost. Each call opens to its
scores, cost breakdown, timing, usage, transcript, and the raw Pipecat log. The
timing block reports end-to-end call duration plus response latency p50, p95,
max and average. On the cascade build the latency is derived from Flux's word
timings and the bot's first audio frame, because Pipecat's latency observer
waits for a VAD stop event that Flux replaces; the live build keeps Pipecat's
observer.

The archive lives on disk, so it survives restarts. Set `CALL_ARCHIVE_DIR` to
change the location. Each call detail page also has an audio player for the
saved recording, or a note that no audio was saved for calls made before the
recording path was fixed. Recordings are stored under `CALL_RECORDING_DIR`.

## Evals

The eval suite covers the greeting, long pauses, barge-in, backchannels,
prompt injection, five regional accents, and pink noise at 15/10/5 dB plus café
babble and TV speech at 10 dB. It runs a real audio conversation: ElevenLabs
voices the candidate, the app's Flux STT transcribes it, and the agent's spoken
reply is transcribed by Deepgram and judged by OpenAI.

```bash
uv run bot.py
# in another terminal
./evals/run.sh run evals/turn_taking.yaml evals/injection.yaml evals/acoustics.yaml
```

The script uses `python -m pipecat.evals` so the repo root is importable for
the scenario's `eval_support.*` factories. Each run is recorded by default to
`recordings/evals/<timestamp>/`, with its logs in `logs/evals/<timestamp>/`.
The same suite runs against the GPT-Live bot with
`--bot-url ws://localhost:7861/ws`; see `evals/README.md` for the comparison
commands.

## Recording

Sessions use Daily cloud audio-only recording. The room is created with
`enable_recording: "cloud-audio-only"`. When the candidate joins, the bot starts
the recording through the Daily REST API as `cloud-audio-only`, so the file is
audio without video composition charges. Daily's `start_cloud_recording` token
flag is not used: it only works with the plain `cloud` mode, which is why it
silently produced no recording before.

```json
{ "type": "cloud-audio-only" }
```

The recording is stopped before the room is deleted and finalized in Daily's
cloud. The front end then polls for it and downloads it to
`logs/recordings/<session_id>.m4a`; the call detail page in the admin viewer
plays it and offers a download. The recording is the mixed call; a clean
candidate WAV for scoring will come from the worker later.

Recording is a separate consent from processing. If a call predates this
recording path, or Daily never started one, the admin page says no audio was
saved for that call; the transcript and scores are still available.

## Configuration

| Variable | Purpose |
|---|---|
| `DAILY_API_KEY` | Creates the Daily room and token |
| `DEEPGRAM_API_KEY` | Flux STT |
| `ELEVENLABS_API_KEY` / `ELEVENLABS_VOICE_ID` | Interviewer voice (Chris, premade) |
| `ELEVENLABS_SPEED` | Voice pace, default 1.1 |
| `OPENAI_API_KEY` / `OPENAI_MODEL` | Interviewer LLM, default `gpt-6-luna` |
| `SCORING_MODEL` | Post-call scoring model, default `gpt-6-luna` |
| `OPENAI_LIVE_MODEL` / `OPENAI_LIVE_VOICE` | GPT-Live interviewer, default `gpt-live-1.1` and `meridian` |
| `OPENAI_LIVE_BACKEND_MODEL` | Responses backend that runs `end_interview`, default `gpt-6-luna` |
| `OPENAI_LIVE_STORE` | `true` keeps a 30-day stereo recording of the live session |
| `SESSION_SECONDS` | Hard maximum interview length, default 300 |
| `MIN_INTERVIEW_SECONDS` | Minimum before the agent may end, default 90 |
| `END_GRACE_SECONDS` | Fallback wait if `end_interview` is not called, default 15 |
| `NO_CLIENT_SECONDS` | Close a room nobody joined after this many seconds, default 60 |
| `ADMIN_TOKEN` | Private call-viewer token; URL is `/admin/calls/<token>` |
| `CALL_ARCHIVE_DIR` | Finished-call archive, default `logs/calls` |
| `CALL_RECORDING_DIR` | Downloaded call audio, default `logs/recordings` |
| `RECORDING_WAIT_SECONDS` | Wait for Daily to finalize a recording, default 180 |
| `EVAL_JUDGE_MODEL` | Pipecat Evals judge, default `gpt-6-luna` |
| `EVAL_CANDIDATE_VOICE_ID` | Eval caller voice; defaults to Sarah (US female) |

## Deployment

Production runs on a GCP VM (`e2-small`, Debian 12, Docker Compose) behind Caddy
at **https://tp.finityalpha.com**, with a static IP and Let's Encrypt.

- `Dockerfile` — Python 3.14 slim, dependencies from `uv.lock`
- `compose.yaml` — app + Caddy; `.env` is read at runtime and excluded from the image
- `Caddyfile` — HTTPS, HSTS, and the `microphone=(self)` policy the call page needs
- `deploy.sh` — copies the working tree to the VM and rebuilds (`GCP_PROJECT` required)
- `GET /health` — liveness plus the number of active sessions

```bash
GCP_PROJECT=your-project ./deploy.sh
```

Each session writes `logs/<room>-<timestamp>.log` inside the container, bind-mounted
to the same path on the host. Container stdout is capped at 10 MB × 3.

## Third-party code

`backchannel/` is copied from
[`pipecat-ai/realtime-context-standard-demo`](https://github.com/pipecat-ai/realtime-context-standard-demo)
(BSD-2-Clause). It wraps the
[`pipecat-ai/backchannel-detector`](https://huggingface.co/pipecat-ai/backchannel-detector)
model. See `backchannel/README.md` and `THIRD_PARTY_NOTICES.md`.

## Not built yet

- Accent fairness eval
- Per-session worker isolation beyond the single-process demo
