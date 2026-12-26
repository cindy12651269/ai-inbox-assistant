"""Knowledge base: file rules and masking, embedders, ingest and delete, audit, CLI (task 1.7)."""

from __future__ import annotations

import json
import math
import sys
import unicodedata

import httpx
import pytest
from sqlalchemy import select

from app.cli import kb as cli
from app.config import Settings
from app.db.base import Base
from app.db.models import KbChunk, KbDocument
from app.domain import kb as rules
from app.llm.base import LLMConfigError
from app.llm.embeddings import (
    EmbeddingError,
    EmbeddingResponse,
    HashingEmbedder,
    OllamaEmbedder,
    make_embedder,
)
from app.services import kb
from tests.conftest import _sqlite_engine, new_session
from tests.factories import ORG, OTHER_ORG, audit_rows

PHONE = "+1 (415) 555-0134"
EMAIL = "support@example.com"
FAQ = f"# Returns\n\nSend a photo of the damage.\n\nCall {PHONE} or write to {EMAIL}.\n".encode()


class FixedEmbedder:
    """Vectors of a chosen size; records its calls."""

    is_baseline = False
    min_similarity = 0.0

    def __init__(self, model: str = "fixed", size: int = 3, fail: Exception | None = None, on_call=None):
        self.model, self.size, self.fail, self.on_call = model, size, fail, on_call
        self.calls: list[list[str]] = []

    def embed(self, texts, *, kind):
        self.calls.append(list(texts))
        if self.on_call:
            self.on_call()
        if self.fail:
            raise self.fail
        return EmbeddingResponse(tuple((1.0,) * self.size for _ in texts), 7, None)


def put(session, embedder=None, *, org=ORG, source="faq.md", content=FAQ):
    return kb.ingest(session, embedder or FixedEmbedder(), org_id=org, source=source, content=content)


def chunks(session, org=ORG) -> list[str]:
    query = select(KbChunk.text).where(KbChunk.org_id == org).order_by(KbChunk.position)
    return list(session.scalars(query))


# --- file rules ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "faq.md",
        "Price list 2026.txt",
        "returns_policy.MD",
        "prices_2026-12-13.md",
        "notes_2026_12_13.md",
        "minutes_2026-12-13_1.md",
        "notes_2026.12.13.md",
    ],
)
def test_plain_text_names_are_accepted(name):
    assert rules.check_source(name) == name


@pytest.mark.parametrize(
    "name",
    [
        "faq.pdf",
        "faq",
        "../faq.md",
        ".env",
        "a/b.md",
        "x" * 120 + ".md",
        "call 415 555 0134.md",
        "tel_4155550134.md",
        "4155550134_notes.md",
        "tel4155550134.txt",
        "notes_2026_13_13.md",  # not a calendar date
        "tel_2026_55_55.md",
    ],
)
def test_other_names_are_refused_without_being_quoted(name):
    with pytest.raises(rules.InvalidDocument) as exc:
        rules.check_source(name)
    assert name not in str(exc.value)


@pytest.mark.parametrize(
    "content",
    [b"", b" \n\n ", b"\xff\xfe\x00", b"a\x00b", b"x" * 2001, b"a\n\n" * 70_000],
)
def test_unusable_content_is_refused(content):
    with pytest.raises(rules.InvalidDocument):
        rules.prepare_chunks(content)


def test_odd_spaces_are_made_plain_and_invisible_characters_removed():
    text = "Price:\u00a0$20\n\n\u3000indented \U0001f469\u200d\U0001f527"
    assert rules.prepare_chunks(text.encode()) == ["Price: $20\n\nindented \U0001f469\U0001f527"]


# Format characters (Cf), and a sample of the invisible ones in other categories.
FORMAT_CHARACTERS = [chr(i) for i in range(sys.maxunicode + 1) if unicodedata.category(chr(i)) == "Cf"]
FORMAT_CHARACTERS += list("\u034f\u115f\u1160\u17b4\u180b\u2065\u3164\ufe0f\uffa0\ufff0\U000e0100")


@pytest.mark.parametrize(
    "template",
    [
        "Call +1 415{}555{}0134 today",
        "Call{}4155550134 today",
        "Dial 4155550134{}ext",
        "Ref A{}123456789 noted",
        "Write to jane{}doe@exa{}mple.com today",
        "Write to janedoe@example{}.{}com today",
        "Write to jane.doe{}1985@example.com today",
        "Write to janedoe@mail{}2.example.com today",
        "Write to janedoe@example.com{}_x today",
        "Call 4155550134{}_home today",
        "Call home_{}4155550134 today",
    ],
)
def test_no_invisible_character_hides_personal_data(template):
    assert len(FORMAT_CHARACTERS) > 100
    for hidden in FORMAT_CHARACTERS:
        [chunk] = rules.prepare_chunks(template.replace("{}", hidden).encode())
        for raw in (
            "5550134",
            "555 0134",
            "555" + hidden,
            "123456789",
            "janedoe",
            "jane.doe",
            "jane" + hidden,
        ):
            assert raw not in chunk, f"U+{ord(hidden):04X}"


def test_packed_paragraphs_keep_dates_and_mask_emails_phones_and_long_ids():
    """There is one masking pass, per paragraph. Each kind of personal data is checked next to a
    date, at both ends of a paragraph, where packing joins it to its neighbour."""
    paragraphs = [
        "Updated 2026-12-13",
        f"{PHONE} is our phone, billing is at {EMAIL}",
        "1. Returns from 2026-01-05 are free. Account 1234567890123",
        "AB 12 is the shelf. Reference A123456789",
        "Write to jane.doe+kb@example.org",
        "Call 415 555 0134",
        "Valid until 2027-01-31.",
    ]
    [chunk] = rules.prepare_chunks("\n\n".join(paragraphs).encode())
    for raw in (PHONE, EMAIL, "555", "1234567890123", "A123456789", "jane.doe"):
        assert raw not in chunk
    for kept in ("2026-12-13", "2026-01-05", "2027-01-31", "1. Returns", "AB 12"):
        assert kept in chunk
    assert "s***@example.com" in chunk and "j***@example.org" in chunk
    assert chunk.count("\n\n") == len(paragraphs) - 1


def test_packing_leaves_dates_and_list_numbers_alone():
    text = "Updated 2026-12-13\n\n1. Returns are free."
    assert rules.prepare_chunks(text.encode()) == [text]


def test_personal_data_is_masked():
    text = "\n".join(rules.prepare_chunks(FAQ))
    assert "555-0134" not in text and "415" not in text and EMAIL not in text
    assert "s***@example.com" in text and "Send a photo of the damage." in text


@pytest.mark.parametrize("offset", range(1180, 1202))
def test_a_split_never_leaves_part_of_a_number(offset):
    paragraph = ("word " * 400)[: offset - 1] + " " + PHONE + " tail" * 20
    out = rules.prepare_chunks(paragraph.encode())
    joined = " ".join(out)
    assert len(out) == 2 and "415" not in joined and "555" not in joined


def test_paragraphs_are_packed_and_long_ones_split():
    short = "\r\n\r\n".join(["alpha " * 50] * 3)
    assert len(rules.prepare_chunks(short.encode())) == 1
    long = rules.prepare_chunks(("beta " * 390).encode())
    assert len(long) == 2 and all(len(c) <= rules.MAX_CHUNK_CHARS for c in long)
    assert " ".join(long).split() == ["beta"] * 390
    unbroken = rules.prepare_chunks(b"y" * 1900)
    assert [len(c) for c in unbroken] == [1200, 700]


# --- embedders ----------------------------------------------------------------------------------


def test_baseline_is_deterministic_and_never_zero():
    embedder = HashingEmbedder()
    a, b, empty = embedder.embed(["Damaged order", "damaged ORDER", "---"], kind="document").vectors
    assert a == b and len(a) == HashingEmbedder.DIMENSIONS
    assert math.isclose(sum(x * x for x in empty), 1.0)


def ollama(reply, model="nomic-embed-text", status=200):
    seen: list[dict] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(status, json=reply)

    transport = httpx.MockTransport(handle)
    embedder = OllamaEmbedder(base_url="http://ollama", model=model, timeout_s=5, transport=transport)
    return embedder, seen


@pytest.mark.parametrize(("kind", "prefix"), [("document", "search_document: "), ("query", "search_query: ")])
def test_ollama_request_and_reply(kind, prefix):
    embedder, seen = ollama({"embeddings": [[1, 0], [0, 1]], "prompt_eval_count": 9})
    out = embedder.embed(["a", "b"], kind=kind)
    assert seen == [{"model": "nomic-embed-text", "input": [prefix + "a", prefix + "b"], "truncate": False}]
    assert out.vectors == ((1.0, 0.0), (0.0, 1.0)) and out.tokens == 9


def test_other_models_get_no_prefix():
    embedder, seen = ollama({"embeddings": [[1]]}, model="all-minilm")
    assert embedder.embed(["a"], kind="query").tokens is None
    assert seen[0]["input"] == ["a"]


@pytest.mark.parametrize(
    "vectors",
    [None, [], [[1]], [[1], [1, 2]], [[0, 0], [1, 1]], [["x"], [1]], [[], []], [1, 2]],
)
def test_unusable_ollama_replies_are_errors(vectors):
    embedder, _ = ollama({"embeddings": vectors})
    with pytest.raises(EmbeddingError):
        embedder.embed(["a", "b"], kind="document")


def test_ollama_http_errors_are_raised():
    embedder, _ = ollama({"error": "no such model"}, status=404)
    with pytest.raises(httpx.HTTPStatusError):
        embedder.embed(["a"], kind="document")


def settings(**env):
    return Settings.from_env(env)


def test_embedder_choice_is_explicit():
    assert make_embedder(settings()).is_baseline
    assert make_embedder(settings(EMBEDDING_PROVIDER="Baseline")).is_baseline
    chosen = make_embedder(settings(EMBEDDING_PROVIDER="ollama", OLLAMA_EMBEDDING_MODEL="nomic-embed-text"))
    assert (chosen.model, chosen.is_baseline) == ("nomic-embed-text", False)
    for env in (
        {"OLLAMA_EMBEDDING_MODEL": "nomic-embed-text"},
        {"EMBEDDING_PROVIDER": "ollama"},
        {"EMBEDDING_PROVIDER": "ollama", "OLLAMA_EMBEDDING_MODEL": "m" * 129},
        {"EMBEDDING_PROVIDER": "openai"},
    ):
        with pytest.raises(LLMConfigError):
            make_embedder(settings(**env))


# --- ingest and delete --------------------------------------------------------------------------


def test_ingest_stores_masked_chunks_and_audits_ids_and_counts(session):
    result = put(session)
    assert (result.outcome, result.chunks) == ("created", 1)
    assert chunks(session) == rules.prepare_chunks(FAQ)
    row = session.scalars(select(KbChunk)).one()
    assert (row.org_id, row.document_id, row.embedding, row.embedding_model) == (
        ORG,
        result.document_id,
        [1.0, 1.0, 1.0],
        "fixed",
    )
    by_action = {a.action: a for a in audit_rows(session)}
    call = by_action["embedding.call"]
    assert (call.model, call.tokens) == ("fixed", 7) and call.latency_ms is not None
    assert call.payload == {
        "org_id": ORG,
        "kb_document_id": str(result.document_id),
        "purpose": "ingest",
        "inputs": 1,
        "valid": True,
    }
    assert by_action["kb.ingest"].payload == {
        "org_id": ORG,
        "kb_document_id": str(result.document_id),
        "outcome": "created",
        "chunks": 1,
        "replaced_chunks": 0,
    }


def test_no_transaction_is_open_during_the_model_call(session):
    seen = []
    put(session, FixedEmbedder(on_call=lambda: seen.append(session.in_transaction())))
    assert seen == [False]


def test_an_unchanged_file_makes_no_call_and_writes_nothing(session):
    first = put(session)
    before = len(audit_rows(session))
    embedder = FixedEmbedder()
    again = put(session, embedder)
    assert (again.outcome, again.document_id) == ("unchanged", first.document_id)
    assert embedder.calls == [] and len(audit_rows(session)) == before


@pytest.mark.parametrize(
    ("embedder", "content"),
    [(FixedEmbedder(), b"New text"), (FixedEmbedder("other", 5), FAQ)],
)
def test_new_text_or_a_new_model_replaces_the_chunks(session, embedder, content):
    first = put(session)
    again = put(session, embedder, content=content)
    assert (again.outcome, again.document_id) == ("replaced", first.document_id)
    rows = session.scalars(select(KbChunk)).all()
    assert [r.embedding_model for r in rows] == [embedder.model]
    assert chunks(session) == rules.prepare_chunks(content)
    assert audit_rows(session, "kb.ingest")[-1].payload["replaced_chunks"] == 1


def test_large_files_are_embedded_in_audited_batches(session):
    content = "\n\n".join(f"{i} " + "word " * 200 for i in range(40)).encode()
    embedder = FixedEmbedder()
    assert put(session, embedder, content=content).chunks == 40
    assert [len(c) for c in embedder.calls] == [32, 8]
    assert [a.payload["inputs"] for a in audit_rows(session, "embedding.call")] == [32, 8]


def test_a_failed_model_call_is_audited_and_stores_nothing(session):
    with pytest.raises(kb.EmbeddingFailed):
        put(session, FixedEmbedder(fail=TimeoutError("secret detail")))
    [row] = audit_rows(session)
    assert row.payload["valid"] is False and row.payload["error"] == "TimeoutError"
    assert session.scalars(select(KbDocument)).all() == []


def test_orgs_do_not_share_documents(session):
    mine = put(session, content=b"acme only")
    theirs = put(session, org=OTHER_ORG, content=b"globex only")
    assert theirs.outcome == "created" and theirs.document_id != mine.document_id
    put(session, content=b"acme changed")
    assert chunks(session, OTHER_ORG) == ["globex only"]
    assert kb.delete_document(session, org_id=ORG, source="faq.md") == 1
    with pytest.raises(kb.KbNotFound):
        kb.delete_document(session, org_id=ORG, source="faq.md")
    assert chunks(session) == [] and chunks(session, OTHER_ORG) == ["globex only"]
    [deleted] = audit_rows(session, "kb.delete")
    assert deleted.payload == {"org_id": ORG, "kb_document_id": str(mine.document_id), "chunks": 1}


def test_audit_rows_hold_no_text_and_no_file_name(session):
    put(session, source="returns-policy.md")
    kb.delete_document(session, org_id=ORG, source="returns-policy.md")
    dumped = json.dumps([[a.actor, a.entity, a.payload] for a in audit_rows(session)])
    for value in ("Returns", "photo", "returns-policy", "example.com", "0134"):
        assert value not in dumped


def test_a_bad_org_id_is_refused(session):
    with pytest.raises(ValueError):
        put(session, org="Maria@example.com")


# --- CLI ----------------------------------------------------------------------------------------


def test_cli_ingests_and_deletes(tmp_path, monkeypatch, capsys):
    url = f"sqlite+pysqlite:///{tmp_path / 'kb.db'}"
    engine = _sqlite_engine(url)
    Base.metadata.create_all(engine)
    monkeypatch.setenv("DATABASE_URL", url)
    (tmp_path / "faq.md").write_bytes(FAQ)
    (tmp_path / "415 555 0134.md").write_bytes(FAQ)
    with pytest.raises(SystemExit) as exc:
        cli.main(["--org", ORG, "ingest", str(tmp_path / "faq.md"), str(tmp_path / "415 555 0134.md")])
    out = capsys.readouterr().out
    assert exc.value.code == 1 and "faq.md: created chunks=1" in out and "file 2: error" in out
    assert "not a model" in out and "0134" not in out
    cli.main(["--org", ORG, "delete", "faq.md"])
    assert "deleted chunks=1" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="no such document"):
        cli.main(["--org", ORG, "delete", "faq.md"])
    with new_session(engine) as s:
        assert s.scalars(select(KbChunk)).all() == []
    engine.dispose()
