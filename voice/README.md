# Voice agent

`assistant.json` is the configuration of the Vapi assistant ([ADR 0049](../docs/decisions/0049-voice-agent.md)): prompt, the three tools, 5 minutes at most, 20 seconds of silence, recording off. It holds no secret; `YOUR-TUNNEL` and `YOUR-CREDENTIAL-ID` are filled in when it is sent to Vapi.

The tools are in `api/app/services/voice.py`, and `api/tests/test_voice.py` fails if the two differ. Change the file here first, then in Vapi.

Setup, a test call and how to stop everything: [deploy.md](../docs/deploy.md#voice-agent-vapi).
