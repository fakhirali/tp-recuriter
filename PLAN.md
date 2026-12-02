# Plan

## Who it is for

Entry-level job candidates, mainly in the Philippines, India and Latin America,
applying for customer-service and similar roles. They are on a phone, often in
a noisy place, and nervous about speaking English in an interview.

## The problem

They need to practise a short spoken interview and hear, in plain language,
what to change before the real one. Existing tools either score "accent" against
a native-speaker ideal or give generic advice that does not use their own words.

## What v1 does

1. Opens from a link in a phone browser. No install, no account.
2. Explains what happens to the voice recording and asks for the microphone.
3. Runs a three-minute voice interview: one AI interviewer, 3–4 entry-level
   customer-service questions, short follow-ups, no talking over the candidate.
4. Shows feedback on fluency, pace and grammar with 2–3 tips quoted from the
   candidate's answers.
5. Lets them try again.

## Decisions

- **Server-side Pipecat pipeline.** The browser only joins a Daily room. Every
  vendor key and every turn decision stays on the server.
- **Daily for WebRTC.** Echo cancellation and mobile audio are handled by the
  transport, not by custom client code.
- **Daily cloud-audio-only recording.** Enabled on the room and candidate token
  by the session server, with its own consent.
- **Deepgram Flux for STT.** Model-native end-of-turn, not silence thresholds.
- **Pipecat's LLM turn-completion gate.** A thinking pause is not a finished
  answer; the LLM marks a turn complete or incomplete before replying.
- **Pipecat's backchannel detector.** A 734k-parameter local ONNX model decides
  whether speech over the bot is "mm-hmm" (keep talking) or "wait" (yield).
- **ElevenLabs for TTS.** Low-latency streaming voice.
- **FastHTML for the client.** Server-rendered, tiny, good on phones. The orb is
  a canvas animation.
- **No accent scoring.** We score clarity/comprehensibility, not how American
  someone sounds.

## Feedback

v1 computes fluency and pace from Deepgram word timings (pause ratio, words per
minute, fillers per minute). Grammar and answer structure come from the
transcript. Tips are tied to exact quotes.

Pronunciation is deliberately deferred: a transcript cannot honestly score it.
The v1.1 option is a post-call second ASR pass on the candidate's clean audio and
flag only words both models miss.

## Success

- The interview feels like a conversation, not a form: no false cut-offs, no
  talking over the candidate, clean recovery from interruptions.
- Feedback is stable: the same audio scores in the same band twice.
- No accent group is penalised on the same scripted answers.
- Voice-to-voice latency under ~1.5s; cost per session measured, not guessed.

## Not building

Accounts, recruiter dashboard, live coaching, accent detection, multi-language
UI, native app, screen-off capture, pronunciation scoring in v1.

## Inputs needed

- Daily, Deepgram, ElevenLabs and OpenAI keys; an ElevenLabs voice ID.
- A public HTTPS hostname for the GCP VM (Daily webhooks and phone testing).
- A decision on repo visibility for the reviewers.
