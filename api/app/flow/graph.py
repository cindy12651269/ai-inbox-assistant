"""LangGraph triage flow (task 1.4).

    classify → urgency → retrieve (memory + KB) → draft → guardrail → human_review
         ↘ needs_human  ↙ (invalid output at classify, urgency or draft)

Every LLM response is validated against its Pydantic schema before it enters the state; an
invalid one ends the run at `needs_human`, so it can never reach the draft step. Nodes put audit
entries in an `AuditBuffer` and the service persists the result. The one write a node causes is
storing a model step's output with its `llm.call` rows (`FlowDeps.steps`, ADR 0030), so that a
run after a failure calls the model only for what is missing.

`human_review` is where the flow pauses: it produces a pending draft, and the run ends there. The
review API (1.5) picks the draft up. There is no LangGraph checkpointer (ADR 0030).
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ValidationError

from app.domain.guardrail import check_draft
from app.domain.ids import is_valid_ref_id
from app.domain.step_key import step_key
from app.domain.triage import Classification, DraftReply, Urgency
from app.flow import prompts
from app.flow.state import (
    RETRY_BACKOFF_S,
    AuditBuffer,
    ClaimLostError,
    FlowDeps,
    MessageView,
    TriageState,
)
from app.llm.base import LLMRequest
from app.llm.schema import provider_schema
from app.llm.transient import is_transient
from app.retrieval.base import ModelCall
from app.services.triage_steps import Saved


def _entity(state: TriageState) -> str:
    return f"message:{state['message'].id}"


def _validation_summary(exc: ValidationError) -> str:
    # Field locations and error types only: never the model's text, which may echo the email.
    errors = exc.errors(include_input=False, include_url=False, include_context=False)
    parts = [f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['type']}" for e in errors[:5]]
    return f"{len(errors)} validation error(s): " + "; ".join(parts)


def _check_claim(deps: FlowDeps, message: MessageView, claimed_at: datetime | None) -> None:
    """Before a model call of a run that stores its steps: ClaimLostError if it was taken over."""
    if deps.steps is None or claimed_at is None:
        return
    if not deps.steps.holds_claim(message.org_id, message.id, claimed_at):
        raise ClaimLostError("the claim on the message was taken over by another run")


def llm_step[S: BaseModel](
    deps: FlowDeps,
    audit: AuditBuffer,
    state: TriageState,
    *,
    step: str,
    system: str,
    prompt: str,
    schema: type[S],
    claimed_at: datetime | None = None,
) -> tuple[S | None, str | None, str]:
    """Call the LLM, validate its JSON against `schema`, and buffer one `llm.call` audit entry per
    attempt. A timeout or connection failure, and a reply that is not valid JSON for the schema, are
    tried again with a growing wait, up to `deps.llm_max_attempts` calls in all (ADR 0019). Nothing
    here sends a message: a retry only repeats the model call.

    Returns (validated output or None, error or None, model name). None with an error means the
    attempts ran out: the caller sends the item to a human. Any other exception propagates.

    With `deps.steps` and the run's `claimed_at`, an output stored for this very call is returned
    without calling the model, and a new valid one is stored at once. ClaimLostError if another run
    has taken the message over by then.
    """
    message = state["message"]
    refs = {"org_id": message.org_id, "step": step, "provider": deps.llm.identity.get("provider")}
    store = deps.steps if claimed_at is not None else None
    if store is not None:
        key = step_key(
            step=step,
            model=deps.llm.model,
            identity=deps.llm.identity,
            system=system,
            prompt=prompt,
            schema=provider_schema(schema),
            max_output_tokens=deps.max_output_tokens,
            think=None,  # the flow never sets it
        )
        if (stored := store.load(message.org_id, message.id, step, key, schema)) is not None:
            audit.add(
                actor=deps.actor,
                action="triage.step_reused",
                entity=_entity(state),
                model=stored.model,  # no tokens or cost: nothing was called
                refs={**refs, "message_id": message.id},
            )
            return stored.output, None, stored.model
    first_entry = len(audit.entries)
    attempts = max(deps.llm_max_attempts, 1)
    parsed, error, model = None, None, deps.llm.model
    for attempt in range(1, attempts + 1):
        if attempt > 1:
            deps.sleep(RETRY_BACKOFF_S * 2 ** (attempt - 2))
        last = attempt == attempts
        _check_claim(deps, message, claimed_at)
        started = time.monotonic()
        attempt_refs = {**refs, "attempt": attempt, "of": attempts}
        try:
            response = deps.llm.complete(
                LLMRequest(
                    task=step,
                    system=system,
                    prompt=prompt,
                    schema=schema,
                    max_output_tokens=deps.max_output_tokens,
                )
            )
        except Exception as exc:
            # The call was made (and may be billed): audit it before anything else happens.
            transient = is_transient(exc)
            audit.add(
                actor=deps.actor,
                action="llm.call",
                entity=_entity(state),
                model=deps.llm.model,
                latency_ms=int((time.monotonic() - started) * 1000),
                refs={
                    **attempt_refs,
                    "valid": False,
                    "error": type(exc).__name__,
                    "will_retry": transient and not last and not deps.defer_outages,
                },
            )
            if not transient or deps.defer_outages:
                raise
            error = f"{type(exc).__name__} on all {attempts} attempt(s)"
            continue
        latency_ms = int((time.monotonic() - started) * 1000)
        model = response.model
        audit.replies += 1
        try:
            parsed, error = schema.model_validate_json(response.text), None
        except ValidationError as exc:
            parsed, error = None, _validation_summary(exc)
        audit.add(
            actor=deps.actor,
            action="llm.call",
            entity=_entity(state),
            model=response.model,
            tokens=response.total_tokens,
            cost_usd=response.cost_usd,
            latency_ms=latency_ms,
            payload={"output": parsed.model_dump(mode="json")} if parsed else {"error": error},
            refs={
                **attempt_refs,
                "valid": parsed is not None,
                "will_retry": parsed is None and not last,
                "input_tokens": response.input_tokens,
                "output_tokens": response.output_tokens,
            },
        )
        if parsed is not None:
            if store is not None:
                # The step, with this step's `llm.call` rows, in one transaction.
                entries = audit.entries[first_entry:]
                for entry in entries:
                    entry.setdefault("row_id", uuid.uuid4())
                saved = store.save(message.org_id, message.id, claimed_at, step, key, parsed, model, entries)
                if saved is Saved.LOST:
                    raise ClaimLostError("the claim on the message was taken over by another run")
                if saved is Saved.STORED:
                    del audit.entries[first_entry:]
                else:
                    audit.unsure.update(entry["row_id"] for entry in entries)
            return parsed, None, model
    if attempts > 1:
        # The state change: no draft is made from invalid output, and a human takes the item.
        audit.add(
            actor=deps.actor,
            action="triage.fallback",
            entity=_entity(state),
            refs={**refs, "attempts": attempts, "reason": "llm_failed_after_retries"},
        )
    return None, error, model


def _failed(step: str, error: str | None) -> dict[str, Any]:
    return {"failed_step": step, "failure": error or "invalid output"}


def build_graph(deps: FlowDeps, audit: AuditBuffer, claimed_at: datetime | None = None):
    """Compile the triage graph. `audit` collects the entries of one run. `claimed_at` is the run's
    claim on a stored message: without it (the eval, measurements) no step is read or stored."""

    def classify(state: TriageState) -> dict[str, Any]:
        out, err, _ = llm_step(
            deps,
            audit,
            state,
            step="classify",
            system=prompts.CLASSIFY_SYSTEM,
            prompt=prompts.classify_prompt(state["message"]),
            schema=Classification,
            claimed_at=claimed_at,
        )
        return {"classification": out} if out else _failed("classify", err)

    def urgency(state: TriageState) -> dict[str, Any]:
        out, err, _ = llm_step(
            deps,
            audit,
            state,
            step="urgency",
            system=prompts.URGENCY_SYSTEM,
            prompt=prompts.urgency_prompt(state["message"], state["classification"]),
            schema=Urgency,
            claimed_at=claimed_at,
        )
        return {"urgency": out} if out else _failed("urgency", err)

    def retrieve(state: TriageState) -> dict[str, Any]:
        msg = state["message"]

        def audit_embedding(call: ModelCall) -> None:
            refs = {"org_id": msg.org_id, "message_id": msg.id, "purpose": "query", "inputs": 1}
            audit.add(
                actor=deps.actor,
                action="embedding.call",
                entity=_entity(state),
                model=call.model,
                tokens=call.tokens,
                cost_usd=call.cost_usd,
                latency_ms=call.latency_ms,
                refs={**refs, "valid": call.error is None, **({"error": call.error} if call.error else {})},
            )

        _check_claim(deps, msg, claimed_at)  # the search embeds the query
        found_passages = deps.kb.search(
            msg.org_id, f"{msg.subject}\n{msg.body}", deps.kb_k, on_call=audit_embedding
        )
        # An unverified address gets no memory: it could be a customer's, typed by a stranger.
        verified = msg.source == "email"
        found_memories = deps.memory.recall(msg.org_id, msg.sender, deps.memory_k) if verified else []
        # Ids are cited and stored unmasked in audit refs: drop any that is not a slug or UUID, so
        # one bad id can never make the audit write (and with it the whole run's trail) fail.
        passages = [p for p in found_passages if is_valid_ref_id(p.id)]
        memories = [m for m in found_memories if is_valid_ref_id(m.id)]
        audit.add(
            actor=deps.actor,
            action="triage.retrieve",
            entity=_entity(state),
            refs={
                "org_id": msg.org_id,
                "passage_ids": [p.id for p in passages],
                "memory_ids": [m.id for m in memories],
                "dropped_unsafe_ids": len(found_passages)
                + len(found_memories)
                - len(passages)
                - len(memories),
            },
        )
        return {"passages": passages, "memories": memories}

    def draft(state: TriageState) -> dict[str, Any]:
        prompt = prompts.draft_prompt(
            state["message"],
            state["classification"],
            state["urgency"],
            state["passages"],
            state["memories"],
        )
        out, err, model = llm_step(
            deps,
            audit,
            state,
            step="draft",
            system=prompts.DRAFT_SYSTEM,
            prompt=prompt,
            schema=DraftReply,
            claimed_at=claimed_at,
        )
        return {"draft": out, "draft_model": model} if out else _failed("draft", err)

    def guardrail(state: TriageState) -> dict[str, Any]:
        reply = state["draft"]
        result = check_draft(
            reply.body,
            reply.cited_passage_ids,
            [p.id for p in state["passages"]],
            category=state["classification"].category,
        )
        audit.add(
            actor=deps.actor,
            action="draft.guardrail",
            entity=_entity(state),
            payload={"reasons": list(result.reasons)},
            refs={
                "org_id": state["message"].org_id,
                "flags": [f.value for f in result.flags],
                "auto_send_allowed": result.auto_send_allowed,
            },
        )
        return {"guardrail": result}

    def human_review(state: TriageState) -> dict[str, Any]:
        return {"draft_id": uuid.uuid4(), "outcome": "pending_review"}

    def needs_human(state: TriageState) -> dict[str, Any]:
        return {"outcome": "needs_human"}

    def route(next_node: str):
        def _route(state: TriageState) -> str:
            return "needs_human" if "failed_step" in state else next_node

        return _route

    g = StateGraph(TriageState)
    for name, fn in (
        ("classify", classify),
        ("urgency", urgency),
        ("retrieve", retrieve),
        ("draft", draft),
        ("guardrail", guardrail),
        ("human_review", human_review),
        ("needs_human", needs_human),
    ):
        g.add_node(name, fn)
    g.add_edge(START, "classify")
    g.add_conditional_edges("classify", route("urgency"), ["urgency", "needs_human"])
    g.add_conditional_edges("urgency", route("retrieve"), ["retrieve", "needs_human"])
    g.add_edge("retrieve", "draft")
    g.add_conditional_edges("draft", route("guardrail"), ["guardrail", "needs_human"])
    g.add_edge("guardrail", "human_review")
    g.add_edge("human_review", END)
    g.add_edge("needs_human", END)
    return g.compile()
