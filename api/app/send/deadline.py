"""An overall deadline around `provider.send` (ADR 0023).

The provider's own timeout (Gmail: httplib2, 60 s) applies to each socket operation, not to the
whole request, so a response that keeps trickling in could take much longer. `call_with_deadline`
bounds how long the send layer WAITS. It does not cancel the call:

- The call runs on a daemon thread. When the deadline passes, the caller gets `DeadlineExceeded`
  and the thread keeps running. Python cannot stop it, and the message may still leave.
- So expiry is never "not sent". The send layer records `send_unknown` and keeps the claim
  (`send_claimed_at`, `outbound_message_id`) untouched. Only reconcile (a Message-ID lookup)
  or a human can move the draft on, and `not_sent` stays refused while this process knows the call
  is still running (`call_in_flight`), on top of the lease.
- The thread never touches the database: a late success is found by reconcile, not stored by the
  thread.

A BaseException from the call (a crash) is re-raised in the caller, exactly as without a deadline.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

_lock = threading.Lock()
_in_flight: dict[str, threading.Thread] = {}


class DeadlineExceeded(Exception):
    """The provider call did not finish in time. It may still be running, and may still succeed."""


def call_in_flight(key: str | None) -> bool:
    """Whether a provider call started by this process under `key` has not returned yet."""
    if key is None:
        return False
    with _lock:
        thread = _in_flight.get(key)
        return thread is not None and thread.is_alive()


def call_with_deadline[T](fn: Callable[[], T], deadline_s: float | None, key: str) -> T:
    """Run `fn`; raise DeadlineExceeded if it takes longer than `deadline_s` (None: no deadline)."""
    if deadline_s is None:
        return fn()
    box: dict[str, object] = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # re-raised in the caller, crashes included
            box["error"] = exc
        finally:
            with _lock:
                if _in_flight.get(key) is threading.current_thread():
                    del _in_flight[key]

    thread = threading.Thread(target=run, name=f"send:{key}", daemon=True)
    with _lock:
        _in_flight[key] = thread
    thread.start()
    thread.join(deadline_s)
    if thread.is_alive():
        raise DeadlineExceeded(f"provider call still running after {deadline_s:g} s")
    error = box.get("error")
    if isinstance(error, BaseException):
        raise error
    return box["value"]  # type: ignore[return-value]
