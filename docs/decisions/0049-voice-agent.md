# ADR 0049: A voice agent on Vapi with three tools, for a caller nobody knows

Date: 2027-01-02 · Status: accepted (task 3.1, #36)

- **Builds on:** [ADR 0011](0011-voice-provider-order.md) (a hosted platform first), [ADR 0031](0031-webhook-gateway.md) (the gateway), [ADR 0014](0014-knowledge-base-storage.md) (the search), [ADR 0022](0022-tasks-and-slack-notifications.md) (tasks)
- **Amends:** ADR 0031: Vapi's time is in milliseconds, and its route takes larger bodies

## Context

A phone call should get answers from the same knowledge base, and leave tasks for the same people, as an email. But a caller is anonymous, and what they say steers a language model that can call our tools.

## Decisions

### Who does what

Vapi runs the call: telephony, speech, the model and the turns. It calls our tools over one webhook, `POST /voice/vapi`, and reports the end of the call there.

- `app/voice/vapi.py` is **the only module that knows Vapi's names**. It turns a message into our own types.
- `app/domain/voice.py` and `app/services/voice.py` hold the tools, limits and audit, and name no platform. The second path (#41) needs one more adapter.
- `voice/assistant.json` is the assistant's configuration: prompt, tools, limits. It holds no secret, and a test compares its tools with the code.

### Three tools, and nothing else

| Tool | What it does |
|---|---|
| `search_knowledge_base` | The drafts' own search. At most 3 passages of 600 characters, without file names |
| `create_task` | A to-do through the task service. Its title is masked and starts with "Phone call, caller not verified" |
| `request_human_handoff` | An urgent callback task, one for each call. The reason is one of three words, never the caller's own |

- **The caller is never identified.** A phone number or a name proves nothing. No tool reads messages, contacts, drafts, tasks or memories, and none sends, approves, changes or deletes. An architecture test holds the voice files to that.
- **So prompt injection can reach only what any caller may reach.** The prompt also forbids more, but nothing relies on it.
- **The whole knowledge base of the org can be read out to any caller.** Only files meant for customers may be in it.
- **A handoff is a callback, not a transfer.** The agent says so, and says at the start that it is an AI.
- **We do not store the caller's number.** The callback task holds the platform's id of the call; a person finds the number there. A call from the browser has no number.
- A paused org's agent still answers: it sends nothing to a contact ([ADR 0039](0039-automation-controls.md)).

### Who may call the webhook

- **The signature is checked twice,** in the gateway and in the API: HMAC-SHA256 over `<timestamp>.<raw body>`, compared in constant time, at most 300 seconds old or ahead. Both read the same test vectors.
- **The org is `VOICE_ORG_ID`,** never anything in the request. `GATEWAY_VAPI_SECRET` and `VOICE_ORG_ID`: both or neither, or the API does not start. The public demo has no such route.
- **Vapi signs no id of the request,** so a captured request could be sent again for 300 seconds. The ids inside the signed body stop that: see the next part.

### Each tool call is decided once, without a new table

The audit rows of a tool call get ids made from the org, the platform, the call's id and the tool call's id (UUID v5). A repeat finds them.

- `voice.tool_started` is committed before the tool runs, `voice.tool_call` holds the outcome. An org's tool calls are admitted one after the other, under an advisory lock.
- **A repeated task call** gets the same answer and makes no second task. **A repeated search** is not run and returns no knowledge.
- A tool call that broke off is not tried again under its id. The agent hears that it did not work, and can call the tool anew.
- The limits are counted from the same rows. So there is **no migration**.

### Limits

| What | Limit |
|---|---|
| Body | 1,000,000 bytes: a report repeats the whole call. The gateway has the same limit, for this route only |
| Arguments | 500 characters for a question, 150 for a task |
| One request | 10 tool calls, and 7 seconds for all of them together |
| One call | 20 tool calls, 3 tasks and 1 callback |
| One org | 60 tool calls a minute, 30 tasks an hour |
| The call itself (Vapi) | 5 minutes, or 20 seconds of silence |

7 seconds is inside the gateway's 10 and the 15 that `assistant.json` gives Vapi. A search that is still running then is given up; the agent offers a callback. Any failure is a fixed sentence. Vapi reads results only from a 200, so a failed tool is a 200 with `error`.

### What is recorded

- **For each tool call:** our ids, the tool's name (`unknown` for any other), an outcome code and the duration.
- **For each call's end:** our id, one of six reasons, the seconds, and the cost as Vapi reports it. **A missing cost is stored as unknown, not as 0.**
- **Never** what the caller said, a number, the arguments, or Vapi's own ids. Model calls inside Vapi are in its cost, not in `/usage`.
- The end of a call is reported once and not retried by default, so a row can be missing if we were down.

### The transcript is #37's

It arrives in the end-of-call message, and `vapi.read` drops it. #37 adds its fields to `CallEnded` and stores them in `services.voice.end_call`, in the same transaction. Until then Vapi's transcript, summary and recording are turned off.

## What we relied on

Read in Vapi's documentation on 2027-01-02:

- [Server authentication](https://docs.vapi.ai/server-url/server-authentication): HMAC credentials. Vapi attaches one only to a saved assistant, not to one passed along with a call.
- [End-of-call report](https://docs.vapi.ai/server-url/end-of-call-report): the default signed format, milliseconds, the fields, `cost`, duplicates.
- [Server events](https://docs.vapi.ai/server-url/events): 20 seconds by default, no retries unless set.
- [Function tools](https://docs.vapi.ai/tools/custom-tools): request and response. The page shows arguments as an object, the [API's schema](https://api.vapi.ai/api-json) as a string; both are read.
- [Call timeouts](https://docs.vapi.ai/documentation/assistants/conversation-behavior/call-timeout-settings): `silenceTimeoutSeconds` is on this page but not in the schema, so the setup says to check it.

## Not done

- **No real call was made.** The tests use a fake caller that sends the documented format. The signature, the field names and the recorded call are to be confirmed by hand ([deploy.md](../deploy.md#voice-agent-vapi)).
- No phone number, no outbound call, no live transfer.
- The caller's words pass through Vapi and its speech and model providers, which have their own retention.
