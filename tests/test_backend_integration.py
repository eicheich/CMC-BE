"""Endpoint integration scenarios use synthetic metadata and never contact external APIs."""

import json

from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.auth import AuthenticatedUser, get_current_user
from app.main import app
from app.schemas import PreviewRequest
from app.supabase import QuotaReservation, get_supabase_client


@pytest.fixture(autouse=True)
def _mock_auth_and_supabase():
    async def fake_consume(_user_id):
        return QuotaReservation(True, "res-test-1", 1, 9, "2026-11-23")

    async def fake_refund(_res_id, _user_id):
        return True

    async def fake_insert(**_kwargs):
        return None

    fake_sb = SimpleNamespace(
        consume_daily_quota=fake_consume,
        refund_daily_quota=fake_refund,
        insert_verification_history=fake_insert,
    )
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(id="00000000-0000-0000-0000-000000000001", role="authenticated")
    app.dependency_overrides[get_supabase_client] = lambda: fake_sb
    try:
        yield
    finally:
        app.dependency_overrides.clear()


RIGHT = {"id": "https://openalex.org/W1", "title": "Attention Is All You Need",
         "publication_year": 2017, "doi": "https://doi.org/10.1234/right",
         "authorships": [{"author": {"display_name": "Ashish Vaswani"}}]}
WRONG = {"id": "https://openalex.org/W2", "title": "Unrelated Research",
         "publication_year": 2022, "doi": "https://doi.org/10.1234/wrong",
         "authorships": [{"author": {"display_name": "Ian Goodfellow"}}]}
SIMILAR = {**WRONG, "title": "Attention Is All You Need: A Survey"}
INCOMPLETE = {**RIGHT, "publication_year": None, "doi": None, "authorships": []}


def crossref(work):
    authors = [entry["author"]["display_name"].split() for entry in work["authorships"]]
    return {"title": [work["title"]], "DOI": work["doi"],
            "author": [{"given": " ".join(parts[:-1]), "family": parts[-1]} for parts in authors],
            "published": {"date-parts": [[work["publication_year"]]]} if work["publication_year"] else {}}


def request_client(monkeypatch, doi_work=None, search_work=None, crossref_fails=False, both_fail=False):
    original = httpx.AsyncClient
    calls = []

    def handler(request):
        calls.append(str(request.url))
        is_crossref = "crossref" in request.url.host
        if both_fail or (crossref_fails and is_crossref):
            return httpx.Response(503)
        work = doi_work if "/works/" in request.url.path else search_work
        if work is None:
            return httpx.Response(404) if "/works/" in request.url.path else httpx.Response(
                200, json={"message": {"items": []}} if is_crossref else {"results": []})
        if is_crossref:
            payload = {"message": crossref(work)} if "/works/" in request.url.path else {
                "message": {"items": [crossref(work)]}}
        else:
            payload = work if "/works/" in request.url.path else {"results": [work]}
        return httpx.Response(200, json=payload)

    monkeypatch.setattr("app.routes.httpx.AsyncClient",
                        lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    return calls


@pytest.mark.parametrize("citation,doi_work,search_work,crossref_fails,both_fail,status,identity,metadata_field,metadata_value,requests", [
    ("Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/right", RIGHT, None,
     False, False, "verified_match", "same", "doi", "match", 2),
    ("Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/wrong", WRONG, RIGHT,
     False, False, "metadata_mismatch", "same", "doi", "mismatch", 4),
    ("Vaswani, A. (2022). Attention Is All You Need.", None, RIGHT,
     False, False, "metadata_mismatch", "same", "year", "mismatch", 2),
    ("Goodfellow, I. (2017). Attention Is All You Need. doi:10.1234/right", RIGHT, RIGHT,
     False, False, "metadata_mismatch", "same", "authors", "mismatch", 4),
    ("Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/wrong", WRONG, None,
     False, False, "metadata_mismatch", "different", "title", "mismatch", 4),
    ("Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/right", None, SIMILAR,
     False, False, "not_found", "different", "title", "unavailable", 4),
    ("Vaswani, A. (2017). Attention Is All You Need.", None, INCOMPLETE,
     False, False, "possible_match", "uncertain", "authors", "unavailable", 2),
    ("Vaswani, A. (2017). Attention Is All You Need.", None, RIGHT,
     True, False, "verified_match", "same", "year", "match", 2),
    ("Vaswani, A. (2017). Attention Is All You Need.", None, None,
     False, True, "verification_unavailable", "uncertain", "doi", "unavailable", 2),
])
def test_preview_integrated_metadata_paths(monkeypatch, citation, doi_work, search_work,
                                           crossref_fails, both_fail, status, identity,
                                           metadata_field, metadata_value, requests):
    calls = request_client(monkeypatch, doi_work, search_work, crossref_fails, both_fail)
    response = TestClient(app).post("/api/v1/verifications/preview", json={"citation": citation})
    assert response.status_code == 200
    body = json.loads(response.text)
    assert set(body) == {"status", "match_score", "input", "best_match", "comparison", "reasons",
                         "identity_assessment", "metadata_assessment"}
    assert body["status"] == status
    assert body["identity_assessment"]["result"] == identity
    assert body["identity_assessment"]["reason"]
    assert body["metadata_assessment"][metadata_field] == metadata_value
    assert set(body["metadata_assessment"].values()) <= {"match", "mismatch", "unavailable"}
    assert len(calls) == requests


def test_duplicate_candidates_from_both_sources_preserve_provenance(monkeypatch):
    calls = request_client(monkeypatch, doi_work=RIGHT)
    import app.verification as verification

    original = verification.fetch_candidates
    captured = []

    async def capture(client, citation, confident):
        works, success = await original(client, citation, confident)
        captured.extend(works)
        return works, success

    monkeypatch.setattr(verification, "fetch_candidates", capture)
    response = TestClient(app).post("/api/v1/verifications/preview", json={
        "citation": "Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/right"})
    assert response.status_code == 200
    assert response.json()["status"] == "verified_match"
    assert len(captured) == 2
    assert {work.source for work in captured} == {"crossref", "openalex"}
    assert len(calls) == 2


def test_cross_source_conflict_is_uncertain_through_endpoint(monkeypatch):
    original = httpx.AsyncClient
    calls = []

    def handler(request):
        calls.append(str(request.url))
        if "crossref" in request.url.host:
            payload = {"message": {"title": ["Unrelated Research"], "DOI": "10.1234/right",
                                   "author": [{"given": "Other", "family": "Person"}]}}
        else:
            payload = RIGHT if "/works/" in request.url.path else {"results": [RIGHT]}
        return httpx.Response(200, json=payload)

    monkeypatch.setattr("app.routes.httpx.AsyncClient",
                        lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    response = TestClient(app).post("/api/v1/verifications/preview", json={
        "citation": "Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/right"})
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "possible_match"
    assert body["identity_assessment"]["result"] == "uncertain"
    assert body["best_match"]["source"] == "openalex"
    assert body["best_match"]["source_url"] == RIGHT["id"]
    assert set(body) == {"status", "match_score", "input", "best_match", "comparison", "reasons",
                         "identity_assessment", "metadata_assessment"}
    assert len(calls) == 4


def test_public_request_schema_and_status_contract():
    assert set(PreviewRequest.model_fields) == {"citation", "style"}
    assert PreviewRequest(citation="Example").style == "apa"
    assert set(app.openapi()["components"]["schemas"]["PreviewResponse"]["properties"]) == {
        "status", "match_score", "input", "best_match", "comparison", "reasons",
        "identity_assessment", "metadata_assessment"}
