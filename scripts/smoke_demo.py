#!/usr/bin/env python3
"""Check a running demo: the page, a new session, and one synthetic email with a cited draft.

Usage: python3 scripts/smoke_demo.py http://localhost:8000
It sends one email, so against the live demo it uses one of the day's places.
"""

import json
import sys
import time
import urllib.request

EMAIL = {"subject": "Quote for office cleaning", "body": "Could you send a quote for weekly cleaning?"}


def call(base: str, path: str, body: dict | None = None, cookie: str = ""):
    request = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode())
    request.add_header("Content-Type", "application/json")
    if cookie:
        request.add_header("Cookie", cookie)
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read().decode(), response.headers


def main(base: str) -> None:
    for attempt in range(60):
        try:
            call(base, "/health")
            break
        except OSError:
            if attempt == 59:
                raise
            time.sleep(2)
    assert "AI Inbox Assistant" in call(base, "/")[0]
    text, headers = call(base, "/demo/start", {})
    cookie = headers["Set-Cookie"].split(";")[0]
    samples = len(json.loads(text)["extractions"])
    assert samples, "no sample attachments: was the database seeded?"
    state = json.loads(call(base, "/demo/emails", EMAIL, cookie)[0])
    draft = state["emails"][0]["draft"]
    assert draft and draft["cited_passages"], "no cited draft"
    print(f"ok: model={state['model']!r} samples={samples} cited={len(draft['cited_passages'])}")


if __name__ == "__main__":
    main(sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://localhost:8000")
