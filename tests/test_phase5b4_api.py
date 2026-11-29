import asyncio
import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from app import auth, usage
from app.config import get_settings
from app.main import app, create_app
from app.supabase import SupabaseClient, get_supabase_client


SUPABASE_URL = "https://example.supabase.co"
PUBLISHABLE_KEY = "sb_publishable_test_only"
OPAQUE_SECRET_KEY = "sb_secret_test_only_opaque_key"


@pytest.fixture(scope="module")
def ec_keys():
    priv = ec.generate_private_key(ec.SECP256R1())
    return priv, priv.public_key()


def _make_jwt(private_key, *, sub: str | None = None, email: str = "user@example.edu", is_anonymous: bool = False) -> str:
    now = datetime.now(UTC)
    claims = {
        "sub": sub or str(uuid4()),
        "aud": "authenticated",
        "iss": f"{SUPABASE_URL}/auth/v1",
        "role": "authenticated",
        "email": email,
        "is_anonymous": is_anonymous,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=15)).timestamp()),
    }
    return jwt.encode(claims, private_key, algorithm="ES256", headers={"kid": "k1"})


class FakeUserSupabase:
    def __init__(self) -> None:
        self.profiles: dict[str, dict] = {}
        self.quotas: dict[tuple[str, str], int] = {}
        self.history: list[dict] = []
        self.requests: list[dict] = []
        self.fail_mode: str | None = None

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append({
            "method": request.method,
            "path": request.url.path,
            "query": dict(request.url.params),
            "apikey": request.headers.get("apikey"),
            "authorization": request.headers.get("authorization"),
        })
        if self.fail_mode == "timeout":
            raise httpx.TimeoutException("db timeout")
        if self.fail_mode == "500":
            return httpx.Response(500, json={"message": "server error"})
        if self.fail_mode == "401":
            return httpx.Response(401, json={"message": "jwt rejected"})
        if self.fail_mode == "403":
            return httpx.Response(403, json={"message": "rls denied"})
        if self.fail_mode == "bad_shape":
            return httpx.Response(200, json={"unexpected": "dict"})

        auth_header = request.headers.get("authorization") or ""
        if not auth_header.startswith("Bearer ") or request.headers.get("apikey") != PUBLISHABLE_KEY:
            return httpx.Response(401, json={"message": "missing user jwt"})
        payload = jwt.decode(auth_header.split(" ", 1)[1], options={"verify_signature": False})
        caller_uid = payload["sub"]
        params = dict(request.url.params)
        path = request.url.path

        if path == "/rest/v1/profiles" and request.method == "GET":
            assert params.get("id") == f"eq.{caller_uid}"
            row = self.profiles.get(caller_uid)
            return httpx.Response(200, json=[row] if row else [])

        if path == "/rest/v1/daily_usage_quotas" and request.method == "GET":
            assert params.get("user_id") == f"eq.{caller_uid}"
            qdate = (params.get("quota_date") or "").removeprefix("eq.")
            if (caller_uid, qdate) not in self.quotas:
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=[{"used_count": self.quotas[(caller_uid, qdate)]}])

        if path == "/rest/v1/verification_history" and request.method == "GET":
            assert params.get("user_id") == f"eq.{caller_uid}"
            rows = [r for r in self.history if r["user_id"] == caller_uid]
            rows.sort(key=lambda r: r["created_at"], reverse=True)
            if "id" in params:
                target_id = params["id"].removeprefix("eq.")
                rows = [r for r in rows if r["id"] == target_id]
                return httpx.Response(200, json=rows[:1])
            offset = int(params.get("offset", "0"))
            limit = int(params.get("limit", "20"))
            return httpx.Response(200, json=rows[offset : offset + limit])

        if path == "/rest/v1/verification_history" and request.method == "DELETE":
            assert params.get("user_id") == f"eq.{caller_uid}"
            target_id = (params.get("id") or "").removeprefix("eq.")
            for idx, row in enumerate(self.history):
                if row["id"] == target_id and row["user_id"] == caller_uid:
                    self.history.pop(idx)
                    return httpx.Response(200, json=[{"id": target_id}])
            return httpx.Response(200, json=[])

        return httpx.Response(404)


@pytest.fixture
def api_env(monkeypatch, ec_keys):
    _, pub = ec_keys
    monkeypatch.setenv("SUPABASE_URL", SUPABASE_URL)
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", PUBLISHABLE_KEY)
    monkeypatch.setenv("SUPABASE_SECRET_KEY", OPAQUE_SECRET_KEY)
    monkeypatch.setenv("SUPABASE_JWT_ALG", "ES256")
    monkeypatch.setattr(
        auth,
        "_get_jwk_client",
        lambda _url: SimpleNamespace(get_signing_key_from_jwt=lambda _tok: SimpleNamespace(key=pub)),
    )

    fake = FakeUserSupabase()
    original = httpx.AsyncClient

    async def override_sb():
        async with original(transport=httpx.MockTransport(fake.handle)) as client:
            yield SupabaseClient(get_settings(), client)

    app.dependency_overrides[get_supabase_client] = override_sb
    try:
        yield fake
    finally:
        app.dependency_overrides.clear()


def _sample_history_row(user_id: str, citation_text: str, created_at: str) -> dict:
    return {
        "id": str(uuid4()),
        "user_id": user_id,
        "citation_text": citation_text,
        "style": "apa",
        "status": "verified_match",
        "match_score": 96.5,
        "parsed_input": {
            "raw_citation": citation_text,
            "title": "Attention Is All You Need",
            "authors": ["Vaswani, A."],
            "year": 2017,
            "doi": "10.1234/right",
        },
        "best_match": {
            "title": "Attention Is All You Need",
            "authors": ["Ashish Vaswani"],
            "year": 2017,
            "doi": "10.1234/right",
            "source": "openalex",
            "source_url": "https://openalex.org/W1",
        },
        "comparison": {
            "title_similarity": 100.0,
            "author_match": 95.0,
            "year_match": True,
            "doi_match": True,
        },
        "reasons": ["Title similarity: 100.0%."],
        "identity_assessment": {"result": "same", "reason": "Title and other metadata support the same publication."},
        "metadata_assessment": {"title": "match", "authors": "match", "year": "match", "doi": "match"},
        "created_at": created_at,
    }


def test_new_endpoints_require_valid_jwt(api_env, ec_keys):
    priv, _ = ec_keys
    client = TestClient(app)
    anon = _make_jwt(priv, is_anonymous=True)
    uid = str(uuid4())

    for method, path in [
        ("GET", "/api/v1/me"),
        ("GET", "/api/v1/quota"),
        ("GET", "/api/v1/verifications/history"),
        ("GET", f"/api/v1/verifications/{uid}"),
        ("DELETE", f"/api/v1/verifications/{uid}"),
    ]:
        assert client.request(method, path).status_code == 401
        assert client.request(method, path, headers={"Authorization": "Bearer invalid"}).status_code == 401
        assert client.request(method, path, headers={"Authorization": f"Bearer {anon}"}).status_code == 403
    assert api_env.requests == []


def test_get_me_existing_and_missing_profile(api_env, ec_keys):
    priv, _ = ec_keys
    client = TestClient(app)
    uid1 = str(uuid4())
    uid2 = str(uuid4())
    api_env.profiles[uid1] = {
        "id": uid1,
        "display_name": "Dr. Alice",
        "created_at": "2026-11-20T01:00:00Z",
        "updated_at": "2026-11-21T02:00:00Z",
    }

    r1 = client.get("/api/v1/me", headers={"Authorization": f"Bearer {_make_jwt(priv, sub=uid1, email='alice@edu.test')}"})
    assert r1.status_code == 200
    assert r1.json() == {
        "id": uid1,
        "email": "alice@edu.test",
        "display_name": "Dr. Alice",
        "created_at": "2026-11-20T01:00:00Z",
        "updated_at": "2026-11-21T02:00:00Z",
    }

    # Pre-trigger user without a profiles row returns safe fallback without failing or creating a row.
    r2 = client.get("/api/v1/me", headers={"Authorization": f"Bearer {_make_jwt(priv, sub=uid2, email='bob@edu.test')}"})
    assert r2.status_code == 200
    assert r2.json() == {
        "id": uid2,
        "email": "bob@edu.test",
        "display_name": None,
        "created_at": None,
        "updated_at": None,
    }


def test_get_quota_empty_partial_and_utc_reset(api_env, ec_keys, monkeypatch):
    priv, _ = ec_keys
    uid = str(uuid4())
    token = _make_jwt(priv, sub=uid)
    client = TestClient(app)

    monkeypatch.setattr(usage, "_utc_now", lambda: datetime(2026, 11, 23, 23, 59, 50, tzinfo=UTC))
    empty = client.get("/api/v1/quota", headers={"Authorization": f"Bearer {token}"})
    assert empty.status_code == 200
    assert empty.json() == {"used": 0, "remaining": 10, "limit": 10, "reset_at": "2026-11-24T00:00:00Z"}
    assert (uid, "2026-11-23") not in api_env.quotas  # Read-only, did not create row

    api_env.quotas[(uid, "2026-11-23")] = 7
    partial = client.get("/api/v1/quota", headers={"Authorization": f"Bearer {token}"})
    assert partial.status_code == 200
    assert partial.json() == {"used": 7, "remaining": 3, "limit": 10, "reset_at": "2026-11-24T00:00:00Z"}

    # Cross UTC midnight -> resets to 0 for the new UTC date.
    monkeypatch.setattr(usage, "_utc_now", lambda: datetime(2026, 11, 24, 0, 0, 5, tzinfo=UTC))
    after_reset = client.get("/api/v1/quota", headers={"Authorization": f"Bearer {token}"})
    assert after_reset.status_code == 200
    assert after_reset.json() == {"used": 0, "remaining": 10, "limit": 10, "reset_at": "2026-11-25T00:00:00Z"}


def test_history_pagination_sorting_and_user_isolation(api_env, ec_keys):
    priv, _ = ec_keys
    user_a = str(uuid4())
    user_b = str(uuid4())
    row1 = _sample_history_row(user_a, "First citation", "2026-11-23T01:00:00Z")
    row2 = _sample_history_row(user_a, "Second citation", "2026-11-23T02:00:00Z")
    row3 = _sample_history_row(user_a, "Third citation", "2026-11-23T03:00:00Z")
    row_b = _sample_history_row(user_b, "Other user secret citation", "2026-11-23T04:00:00Z")
    api_env.history.extend([row1, row2, row3, row_b])

    client = TestClient(app)
    tok_a = _make_jwt(priv, sub=user_a)

    page1 = client.get("/api/v1/verifications/history?limit=2&offset=0", headers={"Authorization": f"Bearer {tok_a}"})
    assert page1.status_code == 200
    b1 = page1.json()
    assert b1["limit"] == 2
    assert b1["offset"] == 0
    assert b1["has_more"] is True
    assert [item["citation_text"] for item in b1["items"]] == ["Third citation", "Second citation"]
    assert "Other user secret citation" not in page1.text

    page2 = client.get("/api/v1/verifications/history?limit=2&offset=2", headers={"Authorization": f"Bearer {tok_a}"})
    assert page2.status_code == 200
    b2 = page2.json()
    assert b2["has_more"] is False
    assert [item["citation_text"] for item in b2["items"]] == ["First citation"]

    # Boundary validation
    assert client.get("/api/v1/verifications/history?limit=0", headers={"Authorization": f"Bearer {tok_a}"}).status_code == 422
    assert client.get("/api/v1/verifications/history?limit=51", headers={"Authorization": f"Bearer {tok_a}"}).status_code == 422
    assert client.get("/api/v1/verifications/history?offset=-1", headers={"Authorization": f"Bearer {tok_a}"}).status_code == 422


def test_history_detail_and_delete_isolation_and_uuid_validation(api_env, ec_keys):
    priv, _ = ec_keys
    user_a = str(uuid4())
    user_b = str(uuid4())
    row_a = _sample_history_row(user_a, "User A citation", "2026-11-23T01:00:00Z")
    row_b = _sample_history_row(user_b, "User B citation", "2026-11-23T02:00:00Z")
    api_env.history.extend([row_a, row_b])
    api_env.quotas[(user_a, "2026-11-23")] = 3

    client = TestClient(app)
    tok_a = _make_jwt(priv, sub=user_a)

    # Invalid UUID -> 422
    assert client.get("/api/v1/verifications/not-a-uuid", headers={"Authorization": f"Bearer {tok_a}"}).status_code == 422
    assert client.delete("/api/v1/verifications/not-a-uuid", headers={"Authorization": f"Bearer {tok_a}"}).status_code == 422

    # Own detail -> 200
    detail = client.get(f"/api/v1/verifications/{row_a['id']}", headers={"Authorization": f"Bearer {tok_a}"})
    assert detail.status_code == 200
    assert detail.json()["id"] == row_a["id"]
    assert detail.json()["input"]["title"] == "Attention Is All You Need"

    # Another user's row or missing UUID -> identical 404
    assert client.get(f"/api/v1/verifications/{row_b['id']}", headers={"Authorization": f"Bearer {tok_a}"}).status_code == 404
    assert client.get(f"/api/v1/verifications/{uuid4()}", headers={"Authorization": f"Bearer {tok_a}"}).status_code == 404

    # Cannot delete another user's row -> 404
    assert client.delete(f"/api/v1/verifications/{row_b['id']}", headers={"Authorization": f"Bearer {tok_a}"}).status_code == 404
    assert any(r["id"] == row_b["id"] for r in api_env.history)

    # Delete own row -> 204 and NEVER refunds quota
    deleted = client.delete(f"/api/v1/verifications/{row_a['id']}", headers={"Authorization": f"Bearer {tok_a}"})
    assert deleted.status_code == 204
    assert not any(r["id"] == row_a["id"] for r in api_env.history)
    assert api_env.quotas[(user_a, "2026-11-23")] == 3
    assert not any("/rpc/" in r["path"] for r in api_env.requests)


@pytest.mark.parametrize("fail_mode,expected_status,expected_code", [
    ("timeout", 503, "DATABASE_UNAVAILABLE"),
    ("500", 503, "DATABASE_UNAVAILABLE"),
    ("bad_shape", 503, "DATABASE_UNAVAILABLE"),
    ("401", 401, "TOKEN_REJECTED"),
    ("403", 403, "FORBIDDEN_DB_ACCESS"),
])
def test_new_endpoints_handle_supabase_errors_safely(api_env, ec_keys, caplog, fail_mode, expected_status, expected_code):
    priv, _ = ec_keys
    token = _make_jwt(priv)
    api_env.fail_mode = fail_mode
    client = TestClient(app)

    with caplog.at_level(logging.WARNING):
        resp = client.get("/api/v1/verifications/history", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == expected_status
    assert resp.json()["detail"]["code"] == expected_code
    assert token not in resp.text
    assert token not in caplog.text
    assert OPAQUE_SECRET_KEY not in resp.text
    assert OPAQUE_SECRET_KEY not in caplog.text


def test_cors_allowed_disallowed_and_wildcard_rejected(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "*, http://localhost:5173/, https://cmc.example.edu/")
    cors_app = create_app()
    client = TestClient(cors_app)

    preflight_ok = client.options(
        "/api/v1/verifications/guest",
        headers={
            "Origin": "https://cmc.example.edu",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, Content-Type",
        },
    )
    assert preflight_ok.status_code == 200
    assert preflight_ok.headers["access-control-allow-origin"] == "https://cmc.example.edu"
    assert preflight_ok.headers["access-control-allow-credentials"] == "true"

    preflight_evil = client.options(
        "/api/v1/verifications/guest",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in preflight_evil.headers

    # Wildcard "*" must never be echoed with credentials enabled
    wildcard_attempt = client.get("/health", headers={"Origin": "*"})
    assert "access-control-allow-origin" not in wildcard_attempt.headers


def test_service_headers_handle_opaque_sb_secret_and_legacy_jwt_keys(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", SUPABASE_URL)
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", PUBLISHABLE_KEY)
    captured: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(dict(request.headers))
        return httpx.Response(200, json=True)

    async def call_once():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await SupabaseClient(get_settings(), client).refund_guest_trial(str(uuid4()))

    # 1. New opaque sb_secret_ key: must NOT send Authorization: Bearer sb_secret_...
    monkeypatch.setenv("SUPABASE_SECRET_KEY", OPAQUE_SECRET_KEY)
    assert asyncio.run(call_once()) is True
    assert captured[-1]["apikey"] == OPAQUE_SECRET_KEY
    assert "authorization" not in captured[-1]

    # 2. Legacy JWT service_role key: sends both apikey and Authorization: Bearer
    legacy_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.sig"
    monkeypatch.setenv("SUPABASE_SECRET_KEY", legacy_jwt)
    assert asyncio.run(call_once()) is True
    assert captured[-1]["apikey"] == legacy_jwt
    assert captured[-1]["authorization"] == f"Bearer {legacy_jwt}"
