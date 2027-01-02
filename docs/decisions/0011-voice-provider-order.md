# 0011 — Voice provider order

- **Status:** Accepted. 3.1 uses Vapi ([ADR 0049](0049-voice-agent.md))
- **Date:** 2026-12-11, planning for tasks 3.1 (#36) and 3.6 (#41)

## Context

Stage 3 needs a voice agent that uses the backend's KB search, task creation and human handoff. The original plan was Twilio Media Streams bridged to OpenAI Realtime, with a hosted platform as an optional variant.

## Decision

- 3.1 uses a voice agent on free credits (Vapi or Retell) or the Twilio trial.
- OpenAI Realtime is optional and is used only with a spending cap set.
- 3.6 is the optional comparison: it builds whichever path 3.1 did not use.

## Reasons

- **Cost control:** free credits and trial minutes stop when used up. Metered realtime audio needs a spending cap to be bounded.
- **Setup effort:** a hosted platform handles telephony and audio streaming and calls our tools over webhooks. The self-built path needs a WebSocket bridge, audio format handling and interruption handling.
- **Latency:** hosted platforms manage turn-taking and streaming. A self-built bridge adds a hop that we would have to tune. Neither has been measured here yet; 3.6 compares them.

## Consequences

- The backend tools must not depend on the provider, so either path can call them.
- Less of the audio pipeline is our own code unless 3.6 is done.
