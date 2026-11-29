import asyncio
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.auth import AuthenticatedUser, get_current_user
from app.main import app
from app.metadata import fetch_candidates, normalize_crossref, normalize_openalex
from app.parser import parse_citation
from app.schemas import Citation, PreviewResponse, Work
from app.supabase import QuotaReservation, get_supabase_client
from app.verification import (assess_identity, assess_metadata, classify, compare,
                              consistency_issues, verify)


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


REFERENCE = "Vaswani, A., et al. (2017). Attention Is All You Need. Advances in Neural Information Processing Systems."
WORK = {"id": "https://openalex.org/W1", "title": "Attention Is All You Need",
        "publication_year": 2017, "doi": "https://doi.org/10.1234/example",
        "authorships": [{"author": {"display_name": "Ashish Vaswani"}}]}


def test_parse_doi_and_year():
    parsed = parse_citation("Smith, J. (2021). Paper Title. https://doi.org/10.1234/ABC.1")
    assert parsed.doi == "10.1234/abc.1"
    assert parsed.year == 2021
    assert parsed.title == "Paper Title"
    assert parsed.authors == ["Smith, J."]


def test_incomplete_citation():
    parsed = parse_citation("Some obscure reference")
    assert parsed.title is None
    assert parsed.authors == []
    assert parsed.year is None
    assert parsed.doi is None
    assert parsed.raw_citation == "Some obscure reference"
    assert parse_citation("doi:10.1234/2017").year is None


def test_metadata_normalization():
    crossref = normalize_crossref({"title": ["A Paper"], "author": [{"given": "Jane", "family": "Doe"}],
                                   "published": {"date-parts": [[2020, 1]]}, "DOI": "10.1234/a", "URL": "https://doi.org/10.1234/a"})
    openalex = normalize_openalex(WORK)
    assert (crossref.title, crossref.authors, crossref.year, crossref.doi, crossref.source) == (
        "A Paper", ["Jane Doe"], 2020, "10.1234/a", "crossref")
    assert (openalex.title, openalex.authors, openalex.year, openalex.source_url) == (
        "Attention Is All You Need", ["Ashish Vaswani"], 2017, "https://openalex.org/W1")


def test_title_similarity_and_doi_mismatch():
    citation = Citation(raw_citation="", title="Attention Is All You Need", doi="10.1234/wrong")
    work = Work(title="Attention Is All You Need", doi="10.1234/example", source="openalex")
    score, comparison, _ = compare(citation, work)
    assert comparison.title_similarity == 100
    assert comparison.doi_match is False
    assert score < 100


@pytest.mark.parametrize("work,identity,status,field,field_state", [
    ({"title": "Attention Is All You Need", "authors": ["Ashish Vaswani"],
      "year": 2017, "doi": "10.1234/example"}, "same", "verified_match", "doi", "match"),
    ({"title": "Attention Is All You Need", "authors": ["Ashish Vaswani"],
      "year": 2022, "doi": "10.1234/example"}, "same", "metadata_mismatch", "year", "mismatch"),
    ({"title": "Attention Is All You Need", "authors": ["Ashish Vaswani"],
      "year": 2017, "doi": "10.1234/other"}, "same", "metadata_mismatch", "doi", "mismatch"),
    ({"title": "Attention Is All You Need", "authors": ["Ian Goodfellow"],
      "year": 2017, "doi": "10.1234/example"}, "same", "metadata_mismatch", "author", "mismatch"),
    ({"title": "Attention Is All You Need: A Survey", "authors": ["Ian Goodfellow"],
      "year": 2022, "doi": "10.1234/other"}, "different", "not_found", "doi", "mismatch"),
    ({"title": "Unrelated research", "authors": ["Ian Goodfellow"],
      "year": 2022, "doi": "10.1234/example"}, "different", "metadata_mismatch", "title", "mismatch"),
    ({"title": "Attention Is All You Need", "authors": [],
      "year": None, "doi": None}, "uncertain", "possible_match", "author", "unavailable"),
    ({"title": "Attention Is All You Need", "authors": ["Ian Goodfellow"],
      "year": None, "doi": None}, "uncertain", "possible_match", "year", "unavailable"),
])
def test_separate_identity_and_metadata_assessments(work, identity, status, field, field_state):
    citation = Citation(raw_citation="", title="Attention Is All You Need",
                        authors=["Vaswani, A."], year=2017, doi="10.1234/example")
    candidate = Work(source="openalex", **work)
    score, comparison, _ = compare(citation, candidate)
    metadata = assess_metadata(citation, comparison)
    issues = consistency_issues(citation, candidate, comparison)
    assert assess_identity(comparison) == identity
    assert getattr(metadata, field) == field_state
    assert classify(citation, comparison, score, issues) == status


def test_missing_metadata_fields_are_unavailable_not_mismatches():
    citation = Citation(raw_citation="", title="Attention Is All You Need",
                        authors=["Vaswani, A."], year=2017, doi="10.1234/example")
    candidate = Work(source="openalex", title="Attention Is All You Need")
    _, comparison, _ = compare(citation, candidate)
    metadata = assess_metadata(citation, comparison)
    assert metadata == ("match", "unavailable", "unavailable", "unavailable", False)


def run_with_mock(citation: str, handler):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await verify(citation, client)
    return asyncio.run(run())


def test_no_candidates_after_successful_search():
    def handler(request):
        return httpx.Response(200, json={"message": {"items": []}} if "crossref" in request.url.host
                              else {"results": []})
    result = run_with_mock(REFERENCE, handler)
    assert result.status == "not_found"
    assert result.best_match is None
    assert result.identity_assessment.result == "uncertain"
    assert result.metadata_assessment.title == "unavailable"


def test_all_providers_failed():
    result = run_with_mock(REFERENCE, lambda request: httpx.Response(503))
    assert result.status == "verification_unavailable"
    assert result.match_score is None
    assert result.identity_assessment.result == "uncertain"
    assert set(result.metadata_assessment.model_dump().values()) == {"unavailable"}


def test_doi_points_to_different_title():
    citation = "Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/example"

    def handler(request):
        if "crossref" in request.url.host:
            return httpx.Response(404)
        return httpx.Response(200, json={**WORK, "title": "A Completely Different Publication"})

    result = run_with_mock(citation, handler)
    assert result.status == "metadata_mismatch"
    assert result.comparison.doi_match is True
    assert any("DOI resolves to a different publication" in reason for reason in result.reasons)
    assert result.identity_assessment.result == "different"
    assert "DOI resolves" in result.identity_assessment.reason
    assert result.metadata_assessment.title == "mismatch"


def test_matching_title_with_wrong_doi():
    citation = "Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/wrong"

    def handler(request):
        if "/works/" in request.url.path:
            return httpx.Response(404)
        return httpx.Response(200, json={"message": {"items": []}} if "crossref" in request.url.host
                              else {"results": [WORK]})

    result = run_with_mock(citation, handler)
    assert result.status == "metadata_mismatch"
    assert result.comparison.doi_match is False
    assert result.identity_assessment.result == "same"
    assert result.metadata_assessment.doi == "mismatch"


def test_old_response_payload_remains_valid_without_new_fields():
    old = {"status": "not_found", "match_score": None,
           "input": {"raw_citation": "Example", "title": None, "authors": [], "year": None, "doi": None},
           "best_match": None,
           "comparison": {"title_similarity": None, "author_match": None,
                          "year_match": None, "doi_match": None},
           "reasons": []}
    response = PreviewResponse.model_validate(old)
    assert response.identity_assessment is None
    assert response.metadata_assessment is None
    assert response.model_dump(mode="json")["identity_assessment"] is None
    assert response.model_dump(mode="json")["metadata_assessment"] is None
    assert response.model_dump(exclude={"identity_assessment", "metadata_assessment"}) == old


def test_new_assessment_schema_serializes_with_typed_fields():
    response = PreviewResponse.model_validate({
        "status": "metadata_mismatch", "input": {"raw_citation": "Example"},
        "identity_assessment": {"result": "same", "reason": "Title and author agree."},
        "metadata_assessment": {"title": "match", "authors": "match",
                                "year": "mismatch", "doi": "unavailable"},
    })
    body = response.model_dump(mode="json")
    assert body["identity_assessment"] == {"result": "same", "reason": "Title and author agree."}
    assert body["metadata_assessment"] == {"title": "match", "authors": "match",
                                           "year": "mismatch", "doi": "unavailable"}


def test_uncertain_identity_and_missing_metadata_are_exposed():
    incomplete = {**WORK, "publication_year": None, "doi": None,
                  "authorships": [{"author": {"display_name": "Ian Goodfellow"}}]}

    def handler(request):
        return httpx.Response(200, json={"message": {"items": []}} if "crossref" in request.url.host
                              else {"results": [incomplete]})

    result = run_with_mock(REFERENCE, handler)
    assert result.status == "possible_match"
    assert result.identity_assessment.result == "uncertain"
    assert result.identity_assessment.reason
    assert result.metadata_assessment.model_dump() == {
        "title": "match", "authors": "mismatch", "year": "unavailable", "doi": "unavailable"}


def test_matching_doi_stops_after_two_requests_and_preserves_both_sources():
    calls = []
    citation = "Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/example"

    def handler(request):
        calls.append(str(request.url))
        if "crossref" in request.url.host:
            return httpx.Response(200, json={"message": {
                "title": [WORK["title"]], "author": [{"given": "Ashish", "family": "Vaswani"}],
                "published": {"date-parts": [[2017]]}, "DOI": "10.1234/EXAMPLE"}})
        return httpx.Response(200, json=WORK)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            works, _ = await fetch_candidates(client, parse_citation(citation))
        return works

    works = asyncio.run(run())
    calls.clear()
    result = run_with_mock(citation, handler)
    assert result.status == "verified_match"
    assert result.best_match.doi == "10.1234/EXAMPLE"
    assert {work.source for work in works} == {"crossref", "openalex"}
    assert len(works) == 2
    assert len(calls) == 2


@pytest.mark.parametrize("crossref_complete,expected_source", [(True, "crossref"), (False, "openalex")])
def test_same_doi_prefers_complete_record_without_merging(crossref_complete, expected_source):
    calls = []
    crossref = {"title": [WORK["title"]], "DOI": "10.1234/example",
                "URL": "https://api.crossref.org/works/10.1234/example"}
    openalex = {**WORK, "authorships": [], "publication_year": None}
    if crossref_complete:
        crossref.update(author=[{"given": "Ashish", "family": "Vaswani"}],
                        published={"date-parts": [[2017]]})
    else:
        openalex = WORK

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, json={"message": crossref} if "crossref" in request.url.host else openalex)

    citation = "Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/example"
    result = run_with_mock(citation, handler)
    assert result.status == "verified_match"
    assert result.identity_assessment.result == "same"
    assert result.best_match.source == expected_source
    assert result.best_match.source_url == (crossref["URL"] if crossref_complete else WORK["id"])
    assert len(calls) == 2


def test_phase4f_same_doi_conflicting_sources_abstains():
    calls = []
    wrong = {"title": ["Unrelated Research"], "DOI": "10.1234/example",
             "author": [{"given": "Other", "family": "Person"}],
             "published": {"date-parts": [[2017]]}}

    def handler(request):
        calls.append(str(request.url))
        if "crossref" in request.url.host:
            return httpx.Response(200, json={"message": wrong} if "/works/" in request.url.path
                                  else {"message": {"items": []}})
        return httpx.Response(200, json=WORK if "/works/" in request.url.path else {"results": [WORK]})

    result = run_with_mock("Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/example", handler)
    assert result.status == "possible_match"
    assert result.identity_assessment.result == "uncertain"
    assert "sources disagree" in result.identity_assessment.reason
    assert result.best_match.source == "openalex"
    assert result.best_match.title == WORK["title"]
    assert len(calls) == 4


def test_same_doi_conflicting_year_is_uncertain():
    crossref = {"title": [WORK["title"]], "DOI": "10.1234/example",
                "author": [{"given": "Ashish", "family": "Vaswani"}],
                "published": {"date-parts": [[2022]]}}

    def handler(request):
        return httpx.Response(200, json={"message": crossref} if "crossref" in request.url.host else WORK)

    result = run_with_mock("Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/example", handler)
    assert result.status == "possible_match"
    assert result.identity_assessment.result == "uncertain"
    assert "year" in result.identity_assessment.reason


def test_same_doi_conflicting_authors_is_uncertain():
    crossref = {"title": [WORK["title"]], "DOI": "10.1234/example",
                "author": [{"given": "Ian", "family": "Goodfellow"}],
                "published": {"date-parts": [[2017]]}}

    def handler(request):
        if "crossref" in request.url.host:
            return httpx.Response(200, json={"message": crossref} if "/works/" in request.url.path
                                  else {"message": {"items": []}})
        return httpx.Response(200, json=WORK if "/works/" in request.url.path else {"results": [WORK]})

    result = run_with_mock("Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/example", handler)
    assert result.status == "possible_match"
    assert result.identity_assessment.result == "uncertain"
    assert "authors" in result.identity_assessment.reason


def test_one_source_without_doi_remains_separate():
    calls = []
    crossref = {"title": [WORK["title"]], "author": [{"given": "Ashish", "family": "Vaswani"}],
                "published": {"date-parts": [[2017]]}}

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, json={"message": crossref} if "crossref" in request.url.host else WORK)

    result = run_with_mock("Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/example", handler)
    assert result.status == "verified_match"
    assert result.best_match.source == "openalex"
    assert result.best_match.doi == WORK["doi"]
    assert len(calls) == 2


def test_different_dois_do_not_group_different_publications():
    citation = Citation(raw_citation="", title=WORK["title"], doi="10.1234/wrong")
    crossref = {"title": ["Unrelated Research"], "DOI": "10.1234/wrong"}
    openalex = {**WORK, "id": "https://openalex.org/W2", "title": "Another Publication",
                "doi": "https://doi.org/10.1234/other"}
    calls = []

    def handler(request):
        calls.append(str(request.url))
        if "/works/" in request.url.path:
            return httpx.Response(200, json={"message": crossref} if "crossref" in request.url.host else openalex)
        return httpx.Response(200, json={"message": {"items": []}} if "crossref" in request.url.host
                              else {"results": []})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_candidates(client, citation)

    works, success = asyncio.run(run())
    assert success is True
    assert {work.doi.lower().removeprefix("https://doi.org/") for work in works} == {
        "10.1234/wrong", "10.1234/other"}
    assert {work.source for work in works} == {"crossref", "openalex"}
    assert len(calls) == 4
    calls.clear()
    result = run_with_mock("Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/wrong", handler)
    assert result.status == "metadata_mismatch"
    assert result.identity_assessment.result == "different"
    assert len(calls) == 4


def test_wrong_doi_still_searches_title_and_selects_intended_work():
    calls = []
    citation = "Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/wrong"
    wrong = {**WORK, "id": "https://openalex.org/W2", "title": "Unrelated research",
             "doi": "https://doi.org/10.1234/wrong",
             "authorships": [{"author": {"display_name": "Other Author"}}]}

    def handler(request):
        calls.append(str(request.url))
        if "/works/" in request.url.path:
            return httpx.Response(200, json={"message": {"title": [wrong["title"]],
                "author": [{"given": "Other", "family": "Author"}], "DOI": "10.1234/wrong"}}
                                  if "crossref" in request.url.host else wrong)
        return httpx.Response(200, json={"message": {"items": []}} if "crossref" in request.url.host
                              else {"results": [WORK]})

    result = run_with_mock(citation, handler)
    assert result.status == "metadata_mismatch"
    assert result.best_match.title == WORK["title"]
    assert result.comparison.doi_match is False
    assert len(calls) == 4


def test_doi_author_conflict_triggers_title_search():
    calls = []
    citation = "Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/wrong"
    wrong = {**WORK, "id": "https://openalex.org/W2", "doi": "10.1234/wrong",
             "authorships": [{"author": {"display_name": "Ian Goodfellow"}}]}

    def handler(request):
        calls.append(str(request.url))
        if "/works/" in request.url.path:
            return httpx.Response(404) if "crossref" in request.url.host else httpx.Response(200, json=wrong)
        return httpx.Response(200, json={"message": {"items": []}} if "crossref" in request.url.host
                              else {"results": [WORK]})

    result = run_with_mock(citation, handler)
    assert result.best_match.authors == ["Ashish Vaswani"]
    assert result.comparison.doi_match is False
    assert len(calls) == 4


def test_failed_doi_lookup_falls_back_to_title_search():
    calls = []
    citation = "Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/wrong"

    def handler(request):
        calls.append(str(request.url))
        if "/works/" in request.url.path:
            return httpx.Response(404)
        return httpx.Response(200, json={"message": {"items": []}} if "crossref" in request.url.host
                              else {"results": [WORK]})

    result = run_with_mock(citation, handler)
    assert result.best_match.title == WORK["title"]
    assert len(calls) == 4


def test_doi_and_title_results_deduplicate_within_each_source():
    citation = Citation(raw_citation="", title="Attention Is All You Need", doi="10.1234/wrong")
    wrong = {**WORK, "title": "Unrelated research", "doi": "https://doi.org/10.1234/wrong"}
    same_openalex_id = {**wrong, "doi": "https://doi.org/10.1234/other"}

    def handler(request):
        if "/works/" in request.url.path:
            return (httpx.Response(200, json={"message": {"title": ["Unrelated research"],
                    "DOI": "10.1234/WRONG"}}) if "crossref" in request.url.host
                    else httpx.Response(200, json=wrong))
        return httpx.Response(200, json={"message": {"items": [
            {"title": ["Unrelated research"], "DOI": "10.1234/WRONG"},
            {"title": [WORK["title"]], "DOI": "10.1234/example"}]}}
            if "crossref" in request.url.host else {"results": [same_openalex_id, WORK]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_candidates(client, citation)

    works, success = asyncio.run(run())
    assert success is True
    assert len(works) == 3
    assert {work.doi.lower().removeprefix("https://doi.org/") for work in works} == {
        "10.1234/wrong", "10.1234/example"}
    assert [(work.source, work.doi.lower().removeprefix("https://doi.org/")) for work in works].count(
        ("crossref", "10.1234/wrong")) == 1


def test_all_doi_and_title_requests_fail():
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(503)

    result = run_with_mock("Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/example", handler)
    assert result.status == "verification_unavailable"
    assert len(calls) == 4


def test_failed_title_search_keeps_doi_candidate():
    calls = []
    wrong = {**WORK, "title": "Unrelated research"}

    def handler(request):
        calls.append(str(request.url))
        if "/works/" in request.url.path:
            return httpx.Response(404) if "crossref" in request.url.host else httpx.Response(200, json=wrong)
        return httpx.Response(503)

    result = run_with_mock("Vaswani, A. (2017). Attention Is All You Need. doi:10.1234/example", handler)
    assert result.status == "metadata_mismatch"
    assert result.best_match.title == "Unrelated research"
    assert len(calls) == 4


def test_invalid_provider_responses():
    result = run_with_mock(REFERENCE, lambda request: httpx.Response(200, text="not json"))
    assert result.status == "verification_unavailable"


@pytest.mark.parametrize("citation,work,status,reason", [
    (REFERENCE, WORK, "verified_match", None),
    (REFERENCE.replace("2017", "2022"), WORK, "metadata_mismatch", "citation states 2022"),
    (REFERENCE.replace("Vaswani, A.", "Goodfellow, I."), WORK, "metadata_mismatch", "Author mismatch: Goodfellow, I."),
    ("Smith, J. (2024). Quantum Banana Networks for Intergalactic Coffee Optimization. Journal of Impossible Computing.", WORK, "not_found", None),
    ("Vaswani, A. (2017). Attention Is All You Need.", WORK, "verified_match", None),
    (REFERENCE, {**WORK, "authorships": []}, "possible_match", None),
    (REFERENCE, {**WORK, "authorships": [{"author": {"display_name": "Vaswani, Ashish"}}]}, "verified_match", None),
    (REFERENCE, {**WORK, "publication_year": None}, "possible_match", None),
    (REFERENCE.replace("Vaswani, A.", "Vaswani, I."), WORK, "possible_match", None),
    (REFERENCE, {**WORK, "authorships": [{"author": {"display_name": "Vaswani"}}]}, "possible_match", None),
])
def test_matching_regressions(citation, work, status, reason):
    def handler(request):
        return httpx.Response(200, json={"message": {"items": []}} if "crossref" in request.url.host
                              else {"results": [work]})

    result = run_with_mock(citation, handler)
    assert result.status == status
    if reason:
        assert any(reason in item for item in result.reasons)
    if reason == "citation states 2022":
        assert result.identity_assessment.result == "same"
        assert result.metadata_assessment.year == "mismatch"
    if reason == "Author mismatch: Goodfellow, I.":
        assert result.identity_assessment.result == "same"
        assert result.metadata_assessment.authors == "mismatch"
    if work.get("authorships") == []:
        assert result.comparison.author_match is None
        assert result.metadata_assessment.authors == "unavailable"


@pytest.mark.parametrize("citation", ["", "   ", "x" * 2001])
def test_invalid_input(citation):
    response = TestClient(app).post("/api/v1/verifications/preview", json={"citation": citation})
    assert response.status_code == 422


def test_preview_endpoint_with_mocked_api(monkeypatch):
    original = httpx.AsyncClient
    calls = []

    def handler(request):
        calls.append(str(request.url))
        if "crossref" in request.url.host:
            return httpx.Response(200, json={"message": {"items": []}})
        return httpx.Response(200, json={"results": [WORK]})

    def client_factory(**kwargs):
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr("app.routes.httpx.AsyncClient", client_factory)
    response = TestClient(app).post("/api/v1/verifications/preview", json={"citation": REFERENCE})
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "verified_match"
    assert body["best_match"]["source"] == "openalex"
    assert body["comparison"]["year_match"] is True
    assert set(body) == {"status", "match_score", "input", "best_match", "comparison", "reasons",
                         "identity_assessment", "metadata_assessment"}
    assert body["identity_assessment"]["result"] == "same"
    assert body["identity_assessment"]["reason"]
    assert body["metadata_assessment"] == {
        "title": "match", "authors": "match", "year": "match", "doi": "unavailable"}
    assert len(calls) == 2
