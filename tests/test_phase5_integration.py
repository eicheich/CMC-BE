import asyncio
import logging
import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from app import auth
from app.config import get_settings
from app.main import app
from app.supabase import SupabaseClient, get_supabase_client


SUPABASE_URL = "https://example.supabase.co"
PUBLISHABLE_KEY = "sb_publishable_test_only_key"
SECRET_KEY = "sb_secret_test_only_never_leak"
GUEST_SECRET = "guest_hmac_test_only_secret_key"

WORK = {
    "id": "https://openalex.org/W1",
    "title": "Attention Is All You Need",
    "publication_year": 2017,
    "doi": "https://doi.org/10.1234/right",
    "authorships": [{"author": {"display_name": "Ashish Vaswani"}}],
}


@pytest.fixture(scope="module")
def ec_keys():
    priv = ec.generate_private_key(ec.SECP256R1())
    return priv, priv.public_key()


def _make_jwt(private_key, *, sub: str | None = None, expired: bool = False, is_anonymous: bool = False) -> str:
    now = datetime.now(UTC)
    exp = now - timedelta(minutes=5) if expired else now + timedelta(minutes=15)
    claims = {
        "sub": sub or str(uuid4()),
        "aud": "authenticated",
        "iss": f"{SUPABASE_URL}/auth/v1",
        "role": "authenticated",
        "email": "user@example.edu",
        "is_anonymous": is_anonymous,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    return jwt.encode(claims, private_key, algorithm="ES256", headers={"kid": "k1"})


class InMemorySupabase:
    def __init__(self) -> None:
        self.daily_counts: dict[str, int] = {}
        self.quota_reservations: dict[str, tuple[str, str]] = {}
        self.guest_rows: list[dict] = []
        self.history_rows: list[dict] = []
        self.calls: list[tuple[str, str]] = []
        self.fail_history_write = False
        self.lock = asyncio.Lock()

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        if request.headers.get("apikey") != SECRET_KEY or "authorization" in request.headers:
            return httpx.Response(401, json={"message": "invalid service key"})

        import json

        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        path = request.url.path

        async with self.lock:
            if path == "/rest/v1/rpc/consume_daily_quota":
                uid = body["p_user_id"]
                used = self.daily_counts.get(uid, 0)
                if used >= 10:
                    return httpx.Response(200, json=[{
                        "allowed": False, "reservation_id": None, "used_count": 10,
                        "remaining": 0, "quota_date": "2026-11-23",
                    }])
                used += 1
                self.daily_counts[uid] = used
                res_id = str(uuid4())
                self.quota_reservations[res_id] = (uid, "reserved")
                return httpx.Response(200, json=[{
                    "allowed": True, "reservation_id": res_id, "used_count": used,
                    "remaining": 10 - used, "quota_date": "2026-11-23",
                }])

            if path == "/rest/v1/rpc/refund_daily_quota":
                res_id = body["p_reservation_id"]
                uid = body["p_user_id"]
                entry = self.quota_reservations.get(res_id)
                if not entry or entry[0] != uid or entry[1] != "reserved":
                    return httpx.Response(200, json=False)
                self.quota_reservations[res_id] = (uid, "refunded")
                self.daily_counts[uid] = max(0, self.daily_counts.get(uid, 0) - 1)
                return httpx.Response(200, json=True)

            if path == "/rest/v1/rpc/reserve_guest_trial":
                c_hash = body["p_cookie_token_hash"]
                ip_hash = body["p_ip_hash"]
                assert re.fullmatch(r"[0-9a-f]{64}", c_hash)
                assert re.fullmatch(r"[0-9a-f]{64}", ip_hash)
                if any(r["cookie_hash"] == c_hash and r["status"] == "reserved" for r in self.guest_rows):
                    return httpx.Response(200, json=[{"allowed": False, "reason": "cookie_used", "reservation_id": None}])
                if sum(1 for r in self.guest_rows if r["cookie_hash"] == c_hash and r["status"] == "refunded") >= 3:
                    return httpx.Response(200, json=[{"allowed": False, "reason": "retry_limit_exceeded", "reservation_id": None}])
                ip_rows = [r for r in self.guest_rows if r["ip_hash"] == ip_hash]
                if len({r["cookie_hash"] for r in ip_rows if r["status"] == "reserved"}) >= 3:
                    return httpx.Response(200, json=[{"allowed": False, "reason": "ip_limit_exceeded", "reservation_id": None}])
                if len(ip_rows) >= 9:
                    return httpx.Response(200, json=[{"allowed": False, "reason": "ip_attempt_limit_exceeded", "reservation_id": None}])
                res_id = str(uuid4())
                self.guest_rows.append({"id": res_id, "cookie_hash": c_hash, "ip_hash": ip_hash, "status": "reserved"})
                return httpx.Response(200, json=[{"allowed": True, "reason": "ok", "reservation_id": res_id}])

            if path == "/rest/v1/rpc/refund_guest_trial":
                res_id = body["p_reservation_id"]
                for row in self.guest_rows:
                    if row["id"] == res_id and row["status"] == "reserved":
                        row["status"] = "refunded"
                        return httpx.Response(200, json=True)
                return httpx.Response(200, json=False)

            if path == "/rest/v1/verification_history" and request.method == "POST":
                if self.fail_history_write:
                    return httpx.Response(500, json={"message": "db write failure"})
                self.history_rows.append(body)
                return httpx.Response(201)

        return httpx.Response(404)


@pytest.fixture
def env_and_mocks(monkeypatch, ec_keys):
    _, public_key = ec_keys
    monkeypatch.setenv("SUPABASE_URL", SUPABASE_URL)
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", PUBLISHABLE_KEY)
    monkeypatch.setenv("SUPABASE_SECRET_KEY", SECRET_KEY)
    monkeypatch.setenv("SUPABASE_JWT_ALG", "ES256")
    monkeypatch.setenv("GUEST_HASH_SECRET", GUEST_SECRET)
    monkeypatch.setenv("GUEST_COOKIE_SECURE", "false")
    monkeypatch.setenv("GUEST_COOKIE_SAMESITE", "lax")
    monkeypatch.delenv("TRUSTED_PROXY_IPS", raising=False)

    monkeypatch.setattr(
        auth,
        "_get_jwk_client",
        lambda _url: SimpleNamespace(get_signing_key_from_jwt=lambda _tok: SimpleNamespace(key=public_key)),
    )

    state = {"provider_mode": "ok", "metadata_calls": 0}
    original_async_client = httpx.AsyncClient

    def metadata_handler(request: httpx.Request) -> httpx.Response:
        state["metadata_calls"] += 1
        mode = state["provider_mode"]
        if mode == "fail":
            return httpx.Response(503)
        if mode == "not_found":
            return httpx.Response(200, json={"message": {"items": []}} if "crossref" in request.url.host else {"results": []})
        if mode == "mismatch":
            wrong_year = {**WORK, "publication_year": 2022}
            return httpx.Response(
                200,
                json={"message": {"items": []}} if "crossref" in request.url.host else {"results": [wrong_year]},
            )
        return httpx.Response(200, json={"message": {"items": []}} if "crossref" in request.url.host else {"results": [WORK]})

    monkeypatch.setattr(
        "app.routes.httpx.AsyncClient",
        lambda **kwargs: original_async_client(
            transport=kwargs.pop("transport", None) or httpx.MockTransport(metadata_handler),
            **kwargs,
        ),
    )

    sb = InMemorySupabase()

    async def override_supabase():
        async with original_async_client(transport=httpx.MockTransport(sb.handle)) as client:
            yield SupabaseClient(get_settings(), client)

    app.dependency_overrides[get_supabase_client] = override_supabase
    try:
        yield sb, state
    finally:
        app.dependency_overrides.clear()


def test_preview_jwt_enforcement_does_not_hit_supabase(env_and_mocks, ec_keys):
    sb, state = env_and_mocks
    priv, _ = ec_keys
    client = TestClient(app)

    assert client.post("/api/v1/verifications/preview", json={"citation": "Test citation"}).status_code == 401
    expired = _make_jwt(priv, expired=True)
    assert client.post(
        "/api/v1/verifications/preview",
        json={"citation": "Test citation"},
        headers={"Authorization": f"Bearer {expired}"},
    ).status_code == 401
    anon = _make_jwt(priv, is_anonymous=True)
    assert client.post(
        "/api/v1/verifications/preview",
        json={"citation": "Test citation"},
        headers={"Authorization": f"Bearer {anon}"},
    ).status_code == 403
    assert sb.calls == []
    assert state["metadata_calls"] == 0


def test_authenticated_quota_1_to_10_and_11th_exceeded(env_and_mocks, ec_keys):
    sb, _ = env_and_mocks
    priv, _ = ec_keys
    user_id = str(uuid4())
    token = _make_jwt(priv, sub=user_id)
    client = TestClient(app)
    payload = {"citation": "Vaswani, A. (2017). Attention Is All You Need."}

    for _ in range(10):
        resp = client.post("/api/v1/verifications/preview", json=payload, headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200
        assert resp.json()["status"] == "verified_match"
        assert resp.headers["X-History-Saved"] == "true"

    exceeded = client.post("/api/v1/verifications/preview", json=payload, headers={"Authorization": f"Bearer {token}"})
    assert exceeded.status_code == 429
    assert exceeded.json()["detail"]["code"] == "DAILY_QUOTA_EXCEEDED"
    assert "reset_at" in exceeded.json()["detail"]
    assert int(exceeded.headers["Retry-After"]) >= 1
    assert len(sb.history_rows) == 10
    assert all(row["user_id"] == user_id for row in sb.history_rows)


def test_concurrent_authenticated_requests_cannot_exceed_quota(env_and_mocks, ec_keys):
    sb, _ = env_and_mocks
    priv, _ = ec_keys
    user_id = str(uuid4())
    token = _make_jwt(priv, sub=user_id)

    async def run_parallel():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            tasks = [
                client.post(
                    "/api/v1/verifications/preview",
                    json={"citation": "Vaswani, A. (2017). Attention Is All You Need."},
                    headers={"Authorization": f"Bearer {token}"},
                )
                for _ in range(15)
            ]
            return await asyncio.gather(*tasks)

    responses = asyncio.run(run_parallel())
    statuses = [r.status_code for r in responses]
    assert statuses.count(200) == 10
    assert statuses.count(429) == 5
    assert sb.daily_counts[user_id] == 10
    assert len(sb.history_rows) == 10


def test_authenticated_refund_on_unavailable_and_no_refund_on_normal_results(env_and_mocks, ec_keys):
    sb, state = env_and_mocks
    priv, _ = ec_keys
    user_id = str(uuid4())
    token = _make_jwt(priv, sub=user_id)
    client = TestClient(app)

    state["provider_mode"] = "fail"
    r1 = client.post(
        "/api/v1/verifications/preview",
        json={"citation": "Vaswani, A. (2017). Attention Is All You Need."},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r1.status_code == 200
    assert r1.json()["status"] == "verification_unavailable"
    assert sb.daily_counts[user_id] == 0
    assert len(sb.history_rows) == 0

    for mode, expected_status in [("not_found", "not_found"), ("mismatch", "metadata_mismatch")]:
        state["provider_mode"] = mode
        resp = client.post(
            "/api/v1/verifications/preview",
            json={"citation": "Vaswani, A. (2017). Attention Is All You Need."},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == expected_status

    assert sb.daily_counts[user_id] == 2
    assert len(sb.history_rows) == 2


def test_history_serialization_and_write_failure_logging(env_and_mocks, ec_keys, caplog):
    sb, _ = env_and_mocks
    priv, _ = ec_keys
    user_id = str(uuid4())
    token = _make_jwt(priv, sub=user_id)
    client = TestClient(app)
    secret_citation = "Unique Secret Citation Text 2017 Attention Is All You Need."

    assert client.post(
        "/api/v1/verifications/preview",
        json={"citation": "x" * 2001},
        headers={"Authorization": f"Bearer {token}"},
    ).status_code == 422

    r_ok = client.post(
        "/api/v1/verifications/preview",
        json={"citation": "Vaswani, A. (2017). Attention Is All You Need."},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r_ok.status_code == 200
    saved = sb.history_rows[0]
    assert saved["style"] == "apa"
    assert 0 <= saved["match_score"] <= 100
    assert set(saved["best_match"]) == {"title", "authors", "year", "doi", "source", "source_url"}
    assert set(saved["parsed_input"]) == {"raw_citation", "title", "authors", "year", "doi"}

    sb.fail_history_write = True
    with caplog.at_level(logging.ERROR):
        r_fail = client.post(
            "/api/v1/verifications/preview",
            json={"citation": secret_citation},
            headers={"Authorization": f"Bearer {token}"},
        )
    assert r_fail.status_code == 200
    assert r_fail.headers["X-History-Saved"] == "false"
    assert sb.daily_counts[user_id] == 2  # Never refunded on DB history write failure
    assert any(rec.message == "verification_history_write_failed" for rec in caplog.records)
    assert secret_citation not in caplog.text
    assert token not in caplog.text
    assert SECRET_KEY not in caplog.text


def test_guest_first_verification_cookie_reuse_and_length_limit(env_and_mocks):
    sb, _ = env_and_mocks
    client = TestClient(app)

    assert client.post("/api/v1/verifications/guest", json={"citation": "x" * 501}).status_code == 422

    r1 = client.post("/api/v1/verifications/guest", json={"citation": "Vaswani, A. (2017). Attention Is All You Need."})
    assert r1.status_code == 200
    assert r1.json()["status"] == "verified_match"
    set_cookie = r1.headers["set-cookie"]
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie
    assert "Max-Age=2592000" in set_cookie
    assert "cmc_guest_trial=" in set_cookie
    assert len(sb.history_rows) == 0

    r2 = client.post("/api/v1/verifications/guest", json={"citation": "Vaswani, A. (2017). Attention Is All You Need."})
    assert r2.status_code == 429
    assert r2.json()["detail"]["code"] == "GUEST_TRIAL_USED"


def test_guest_retries_up_to_two_on_provider_failure_then_rejected(env_and_mocks):
    sb, state = env_and_mocks
    state["provider_mode"] = "fail"
    client = TestClient(app)
    payload = {"citation": "Vaswani, A. (2017). Attention Is All You Need."}

    for _ in range(3):
        resp = client.post("/api/v1/verifications/guest", json=payload)
        assert resp.status_code == 200
        assert resp.json()["status"] == "verification_unavailable"

    assert len(sb.guest_rows) == 3
    assert len({row["id"] for row in sb.guest_rows}) == 3
    assert all(row["status"] == "refunded" for row in sb.guest_rows)

    fourth = client.post("/api/v1/verifications/guest", json=payload)
    assert fourth.status_code == 429
    assert fourth.json()["detail"]["code"] == "GUEST_RETRY_LIMIT_EXCEEDED"


def test_guest_ip_limits_and_trusted_proxy_headers(env_and_mocks, monkeypatch):
    sb, _ = env_and_mocks
    payload = {"citation": "Vaswani, A. (2017). Attention Is All You Need."}

    # Untrusted X-Forwarded-For must be ignored: 4 distinct clients all share testclient IP -> 4th blocked.
    for idx in range(3):
        c = TestClient(app)
        r = c.post("/api/v1/verifications/guest", json=payload, headers={"X-Forwarded-For": f"198.51.100.{idx + 1}"})
        assert r.status_code == 200
    r4 = TestClient(app).post("/api/v1/verifications/guest", json=payload, headers={"X-Forwarded-For": "198.51.100.99"})
    assert r4.status_code == 429
    assert r4.json()["detail"]["code"] == "GUEST_IP_LIMIT_EXCEEDED"

    # When TestClient peer ("testclient" / fallback) isn't an IP, test extract_client_ip directly with trusted proxy.
    from starlette.requests import Request as StarletteRequest

    def make_req(peer: str, xff: str) -> StarletteRequest:
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/verifications/guest",
            "headers": [(b"x-forwarded-for", xff.encode("ascii"))],
            "client": (peer, 12345),
        }
        return StarletteRequest(scope)

    from app.usage import extract_client_ip

    # Spoofed client from untrusted peer: XFF ignored
    assert extract_client_ip(make_req("203.0.113.5", "1.2.3.4"), ("127.0.0.1/32",)) == "203.0.113.5"
    # Trusted local proxy: skips right-most trusted hop and picks real client IP
    assert extract_client_ip(make_req("127.0.0.1", "8.8.8.8, 198.51.100.42, 127.0.0.1"), ("127.0.0.1/32",)) == "198.51.100.42"
    assert len(sb.guest_rows) == 3


@pytest.mark.parametrize(
    "outcome",
    [
        httpx.TimeoutException("timeout"),
        httpx.ConnectError("network down"),
        httpx.Response(401, json={"error": "unauthorized"}),
        httpx.Response(403, json={"error": "forbidden"}),
        httpx.Response(429, json={"error": "rate_limited"}),
        httpx.Response(500, json={"error": "server_error"}),
        httpx.Response(404, json={"error": "missing_rpc"}),
    ],
)
def test_supabase_errors_fail_closed_with_zero_retries(monkeypatch, ec_keys, outcome):
    priv, pub = ec_keys
    monkeypatch.setenv("SUPABASE_URL", SUPABASE_URL)
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", PUBLISHABLE_KEY)
    monkeypatch.setenv("SUPABASE_SECRET_KEY", SECRET_KEY)
    monkeypatch.setenv("SUPABASE_JWT_ALG", "ES256")
    monkeypatch.setenv("GUEST_HASH_SECRET", GUEST_SECRET)
    monkeypatch.setattr(
        auth,
        "_get_jwk_client",
        lambda _url: SimpleNamespace(get_signing_key_from_jwt=lambda _tok: SimpleNamespace(key=pub)),
    )

    sb_calls = 0
    meta_calls = 0
    original = httpx.AsyncClient

    def sb_handler(_request):
        nonlocal sb_calls
        sb_calls += 1
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def meta_handler(_request):
        nonlocal meta_calls
        meta_calls += 1
        return httpx.Response(200, json={"results": [WORK]})

    async def override_sb():
        async with original(transport=httpx.MockTransport(sb_handler)) as client:
            yield SupabaseClient(get_settings(), client)

    monkeypatch.setattr(
        "app.routes.httpx.AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(meta_handler), **kwargs),
    )
    app.dependency_overrides[get_supabase_client] = override_sb
    try:
        token = _make_jwt(priv)
        resp = TestClient(app).post(
            "/api/v1/verifications/preview",
            json={"citation": "Vaswani, A. (2017). Attention Is All You Need."},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 503
        assert sb_calls == 1
        assert meta_calls == 0
        assert SECRET_KEY not in resp.text
        assert token not in resp.text
    finally:
        app.dependency_overrides.clear()


def test_missing_config_returns_503_and_isolates_secrets(monkeypatch, ec_keys):
    priv, pub = ec_keys
    monkeypatch.setenv("SUPABASE_URL", SUPABASE_URL)
    monkeypatch.setenv("SUPABASE_JWT_ALG", "ES256")
    monkeypatch.delenv("SUPABASE_SECRET_KEY", raising=False)
    monkeypatch.delenv("GUEST_HASH_SECRET", raising=False)
    monkeypatch.setattr(
        auth,
        "_get_jwk_client",
        lambda _url: SimpleNamespace(get_signing_key_from_jwt=lambda _tok: SimpleNamespace(key=pub)),
    )

    client = TestClient(app)
    token = _make_jwt(priv)
    r_auth = client.post(
        "/api/v1/verifications/preview",
        json={"citation": "Vaswani, A. (2017). Attention Is All You Need."},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r_auth.status_code == 503
    assert r_auth.json()["detail"]["code"] == "SERVICE_MISCONFIGURED"

    r_guest = client.post(
        "/api/v1/verifications/guest",
        json={"citation": "Vaswani, A. (2017). Attention Is All You Need."},
    )
    assert r_guest.status_code == 503
    assert r_guest.json()["detail"]["code"] == "SERVICE_MISCONFIGURED"


def test_guest_cookie_secure_flag_in_production_mode(env_and_mocks, monkeypatch):
    monkeypatch.setenv("GUEST_COOKIE_SECURE", "true")
    monkeypatch.setenv("GUEST_COOKIE_SAMESITE", "none")
    client = TestClient(app, base_url="https://testserver")
    resp = client.post("/api/v1/verifications/guest", json={"citation": "Vaswani, A. (2017). Attention Is All You Need."})
    assert resp.status_code == 200
    set_cookie = resp.headers["set-cookie"]
    assert "Secure" in set_cookie
    assert "SameSite=none" in set_cookie


def test_supabase_query_as_user_uses_publishable_key_and_user_jwt(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", SUPABASE_URL)
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", PUBLISHABLE_KEY)
    monkeypatch.setenv("SUPABASE_SECRET_KEY", SECRET_KEY)
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["apikey"] = request.headers.get("apikey")
        captured["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json=[{"id": "1"}])

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            sb = SupabaseClient(get_settings(), client)
            return await sb.query_as_user("GET", "profiles", user_jwt="user.jwt.token")

    rows = asyncio.run(run())
    assert rows == [{"id": "1"}]
    assert captured["apikey"] == PUBLISHABLE_KEY
    assert captured["auth"] == "Bearer user.jwt.token"
    assert SECRET_KEY not in captured.values()


def test_guest_cannot_forge_cookie_or_reservation_id_and_hits_ip_attempt_limit(env_and_mocks):
    sb, state = env_and_mocks
    state["provider_mode"] = "fail"
    payload = {"citation": "Vaswani, A. (2017). Attention Is All You Need.", "reservation_id": "forged-id"}

    # 3 distinct clients each fail 3 times = 9 total attempts from the same IP.
    for _ in range(3):
        c = TestClient(app)
        for _ in range(3):
            resp = c.post("/api/v1/verifications/guest", json=payload)
            assert resp.status_code == 200
            assert resp.json()["status"] == "verification_unavailable"
        assert all(row["id"] != "forged-id" for row in sb.guest_rows)

    # 4th client with a forged cookie must still hit IP attempt limit (9/24h).
    c4 = TestClient(app)
    c4.cookies.set("cmc_guest_trial", "forged_token_value_123456789012345.00000000000000000000000000000000")
    blocked = c4.post("/api/v1/verifications/guest", json=payload)
    assert blocked.status_code == 429
    assert blocked.json()["detail"]["code"] == "GUEST_IP_ATTEMPT_LIMIT_EXCEEDED"
    assert len(sb.guest_rows) == 9


@pytest.mark.parametrize("provider_outcome", ["rate_limit", "timeout"])
def test_provider_rate_limit_and_timeout_refund_quota_and_guest(monkeypatch, ec_keys, provider_outcome):
    priv, pub = ec_keys
    monkeypatch.setenv("SUPABASE_URL", SUPABASE_URL)
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", PUBLISHABLE_KEY)
    monkeypatch.setenv("SUPABASE_SECRET_KEY", SECRET_KEY)
    monkeypatch.setenv("SUPABASE_JWT_ALG", "ES256")
    monkeypatch.setenv("GUEST_HASH_SECRET", GUEST_SECRET)
    monkeypatch.setenv("GUEST_COOKIE_SECURE", "false")
    monkeypatch.setattr(
        auth,
        "_get_jwk_client",
        lambda _url: SimpleNamespace(get_signing_key_from_jwt=lambda _tok: SimpleNamespace(key=pub)),
    )

    sb = InMemorySupabase()
    original = httpx.AsyncClient

    def meta_handler(_request):
        if provider_outcome == "rate_limit":
            return httpx.Response(429, json={"error": "rate limit"})
        raise httpx.TimeoutException("provider timeout")

    async def override_sb():
        async with original(transport=httpx.MockTransport(sb.handle)) as client:
            yield SupabaseClient(get_settings(), client)

    monkeypatch.setattr(
        "app.routes.httpx.AsyncClient",
        lambda **kwargs: original(
            transport=kwargs.pop("transport", None) or httpx.MockTransport(meta_handler),
            **kwargs,
        ),
    )
    app.dependency_overrides[get_supabase_client] = override_sb
    try:
        user_id = str(uuid4())
        token = _make_jwt(priv, sub=user_id)
        client = TestClient(app)

        auth_resp = client.post(
            "/api/v1/verifications/preview",
            json={"citation": "Vaswani, A. (2017). Attention Is All You Need."},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert auth_resp.status_code == 200
        assert auth_resp.json()["status"] == "verification_unavailable"
        assert sb.daily_counts[user_id] == 0
        assert len(sb.history_rows) == 0

        guest_resp = client.post(
            "/api/v1/verifications/guest",
            json={"citation": "Vaswani, A. (2017). Attention Is All You Need."},
        )
        assert guest_resp.status_code == 200
        assert guest_resp.json()["status"] == "verification_unavailable"
        assert len(sb.guest_rows) == 1
        assert sb.guest_rows[0]["status"] == "refunded"
    finally:
        app.dependency_overrides.clear()
