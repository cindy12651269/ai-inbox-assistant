"""Extraction review over HTTP: identity, org isolation, paging and status codes."""

from __future__ import annotations

from datetime import timedelta
from typing import get_args

import pytest
from sqlalchemy import update

from app.api.extractions import FieldName
from app.config import Settings
from app.db.models import Document, Extraction
from app.domain.documents import MAX_DOCUMENT_BYTES
from app.domain.extraction import FIELD_NAMES
from tests.factories import NOW, ORG, OTHER_ORG, add_extraction, audit_rows
from tests.test_api import H_OTHER, H, _call, client, provider, settings_box  # noqa: F401

ENDPOINTS = [
    ("get", "/extractions", None),
    ("get", "/extractions/{id}", None),
    ("post", "/extractions/{id}/approve", {"expected_version": 1}),
    ("post", "/extractions/{id}/correct", {"expected_version": 1, "fields": {"total": "5.00"}}),
    ("post", "/extractions/{id}/reject", {"expected_version": 1, "reason": "no"}),
    ("post", "/extractions/{id}/reopen", {"expected_version": 1}),
    ("get", "/extractions/{id}/document", None),
]


def untouched(session, x) -> bool:
    session.expire_all()
    row = session.get(Extraction, x.id)
    same = (row.status, row.version) == ("needs_review", 1) and audit_rows(session) == []
    session.rollback()  # end the read: the client shares this SQLite connection
    return same


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS)
@pytest.mark.parametrize(
    "headers",
    [{}, {"X-Dev-Reviewer": "ana"}, {"X-Dev-Org": ORG}, {"X-Dev-Reviewer": "a@b.com", "X-Dev-Org": ORG}],
)
def test_missing_or_invalid_identity_is_401(client, session, method, path, body, headers):  # noqa: F811
    x = add_extraction(session)
    assert _call(client, method, path, body, x.id, headers).status_code == 401
    assert untouched(session, x)


@pytest.mark.parametrize("env", [{"DEV_REVIEWER_HEADER_ENABLED": ""}, {"APP_ENV": "production"}])
@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS)
def test_identity_fails_closed(client, session, settings_box, env, method, path, body):  # noqa: F811
    settings_box["settings"] = Settings.from_env({"DEV_REVIEWER_HEADER_ENABLED": "true", **env})
    x = add_extraction(session)
    assert _call(client, method, path, body, x.id, H).status_code == 401


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS[1:])
def test_other_org_gets_404(client, session, method, path, body):  # noqa: F811
    x = add_extraction(session)
    assert _call(client, method, path, body, x.id, H_OTHER).status_code == 404
    assert untouched(session, x)


def test_list_defaults_to_needs_review_and_pages_within_the_org(client, session):  # noqa: F811
    # Pairs share a created_at, so the id has to break the tie.
    mine = [add_extraction(session, created_at=NOW + timedelta(minutes=i // 2)) for i in range(5)]
    add_extraction(session, org_id=OTHER_ORG)
    add_extraction(session, status="validated", issues=())
    seen, params = [], {"limit": 1}
    while True:
        page = client.get("/extractions", headers=H, params=params).json()
        seen += [i["id"] for i in page["items"]]
        if not page["next_cursor"]:
            break
        params["cursor"] = page["next_cursor"]
    assert seen == [str(x.id) for x in sorted(mine, key=lambda x: (x.created_at, x.id))]
    validated = client.get("/extractions", headers=H, params={"status": "validated"}).json()["items"]
    assert [i["status"] for i in validated] == ["validated"]


@pytest.mark.parametrize("path", ["/extractions", "/drafts"])
@pytest.mark.parametrize(
    "params",
    [
        {"status": "bogus"},
        {"limit": 0},
        {"limit": 101},
        {"cursor": "%%%"},
        # 0001-01-01T00:00:00+14:00|<uuid>: out of range once converted to UTC
        {"cursor": "MDAwMS0wMS0wMVQwMDowMDowMCsxNDowMHwwMDAwMDAwMC0wMDAwLTAwMDAtMDAwMC0wMDAwMDAwMDAwMDA="},
    ],
)
def test_bad_list_params_are_422(client, path, params):  # noqa: F811
    assert client.get(path, headers=H, params=params).status_code == 422


def test_detail_shows_fields_issues_and_sources(client, session):  # noqa: F811
    x = add_extraction(session, issues=[("total", "missing"), ("vendor", "low_confidence")])
    body = client.get(f"/extractions/{x.id}", headers=H).json()
    assert [f["name"] for f in body["fields"]] == list(FIELD_NAMES)
    assert [i["blocking"] for i in body["issues"]] == [True, False]
    assert [s["filename"] for s in body["sources"]] == ["invoice.pdf"]


def test_approve_then_correct_then_reject_over_http(client, session):  # noqa: F811
    x = add_extraction(session, values={"total": None}, issues=[("total", "missing")])
    url = f"/extractions/{x.id}"
    r = client.post(f"{url}/approve", headers=H, json={"expected_version": 1})
    assert r.status_code == 422 and r.json()["detail"] == {
        "error": "blocking_issues",
        "issues": [{"field": "total", "problem": "missing", "blocking": True}],
    }
    body = {"expected_version": 1, "fields": {"total": "2.315,50"}}
    assert client.post(f"{url}/correct", headers=H, json=body).status_code == 422
    assert untouched(session, x)

    body["fields"]["total"] = "2315.50"
    r = client.post(f"{url}/correct", headers=H, json=body)
    assert r.status_code == 200 and r.json()["changed"] is True
    out = r.json()["extraction"]
    assert (out["status"], out["version"], out["reviewed_by"]) == ("corrected", 2, "reviewer:ana")
    assert client.post(f"{url}/correct", headers=H, json=body).json()["changed"] is False
    r = client.post(f"{url}/reject", headers=H, json={"expected_version": 2, "reason": "no"})
    assert r.status_code == 409


@pytest.mark.parametrize(
    ("action", "body"),
    [
        ("approve", {}),
        ("approve", {"expected_version": 1, "status": "approved"}),
        ("correct", {"expected_version": 1}),
        ("correct", {"expected_version": 1, "fields": {"iban": "x"}}),
        ("correct", {"expected_version": 1, "fields": {"total": 5}}),
        ("correct", {"expected_version": 1, "fields": {"vendor": "x" * 201}}),
        ("correct", {"expected_version": 1, "fields": {"vendor": "a\x00"}}),
        ("correct", {"expected_version": 1, "doc_type": "unknown"}),
        ("reject", {"expected_version": 1}),
        ("reject", {"expected_version": 1, "reason": "x" * 1001}),
        ("reject", {"expected_version": 1, "reason": " "}),
        ("reject", {"expected_version": 1, "reason": "a\x00"}),
    ],
)
def test_bad_bodies_are_422(client, session, action, body):  # noqa: F811
    import json

    x = add_extraction(session)
    r = client.post(
        f"/extractions/{x.id}/{action}",
        headers={**H, "Content-Type": "application/json"},
        content=json.dumps(body),
    )
    assert r.status_code == 422 and untouched(session, x)


def test_reopen_over_http(client, session):  # noqa: F811
    x = add_extraction(session, status="validated", issues=())
    url = f"/extractions/{x.id}/reopen"
    r = client.post(url, headers=H, json={"expected_version": 1})
    assert r.status_code == 200 and r.json()["changed"] is True
    out = r.json()["extraction"]
    assert (out["status"], out["version"], out["reviewed_by"]) == ("needs_review", 2, "reviewer:ana")
    assert client.post(url, headers=H, json={"expected_version": 1}).json()["changed"] is False
    other = add_extraction(session)
    r = client.post(f"/extractions/{other.id}/reopen", headers=H, json={"expected_version": 1})
    assert r.status_code == 409


def _set_document(session, x, **values):
    session.execute(update(Document).where(Document.id == x.document_id).values(**values))
    session.commit()


@pytest.mark.parametrize(
    ("stored", "served", "extension"),
    [
        ("application/pdf", "application/pdf", "pdf"),
        ("image/png", "image/png", "png"),
        ("image/jpeg", "image/jpeg", "jpg"),
        ("text/html", "application/octet-stream", "bin"),
    ],
)
def test_download_is_an_attachment_and_audited(client, session, stored, served, extension):  # noqa: F811
    x = add_extraction(session)
    _set_document(session, x, content_type=stored)
    r = client.get(f"/extractions/{x.id}/document", headers=H)
    assert r.status_code == 200 and r.content == b"%PDF"
    assert r.headers["content-type"] == served
    assert r.headers["content-disposition"] == f'attachment; filename="document-{x.document_id}.{extension}"'
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "private, no-store"
    assert r.headers["content-security-policy"] == "sandbox"
    session.expire_all()
    [row] = audit_rows(session)
    assert (row.action, row.actor) == ("document.download", "reviewer:ana")
    assert row.payload == {
        "org_id": ORG,
        "extraction_id": str(x.id),
        "document_id": str(x.document_id),
        "content_type": served,
        "size_bytes": 4,
    }


@pytest.mark.parametrize(
    ("values", "status"),
    [({"size_bytes": MAX_DOCUMENT_BYTES + 1}, 413), ({"org_id": OTHER_ORG}, 404)],
)
def test_refused_download_serves_and_records_nothing(client, session, values, status):  # noqa: F811
    x = add_extraction(session)
    _set_document(session, x, **values)
    r = client.get(f"/extractions/{x.id}/document", headers=H)
    assert r.status_code == status and b"%PDF" not in r.content
    session.expire_all()
    assert audit_rows(session) == []


def test_field_names_match_the_domain():
    assert get_args(FieldName) == FIELD_NAMES


def test_unknown_extraction_is_404(client):  # noqa: F811
    url = "/extractions/00000000-0000-0000-0000-000000000000"
    assert client.get(url, headers=H).status_code == 404
    assert client.get(f"{url}/document", headers=H).status_code == 404
