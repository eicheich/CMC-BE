from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app import auth
from app.auth import AuthenticatedUser, get_current_user
from app.config import load_dotenv_file


SUPABASE_URL = "https://example.supabase.co"
ISSUER = f"{SUPABASE_URL}/auth/v1"
HS256_SECRET = "test-only-hs256-secret-key-32-bytes-min"


@pytest.fixture(scope="module")
def ec_keys():
    private_key = ec.generate_private_key(ec.SECP256R1())
    other_private_key = ec.generate_private_key(ec.SECP256R1())
    return private_key, private_key.public_key(), other_private_key


def _make_claims(**overrides) -> dict:
    now = datetime.now(UTC)
    claims = {
        "sub": str(uuid4()),
        "aud": "authenticated",
        "iss": ISSUER,
        "role": "authenticated",
        "email": "user@example.com",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=15)).timestamp()),
    }
    claims.update(overrides)
    return claims


def _make_es256_token(private_key, **claim_overrides) -> str:
    return jwt.encode(_make_claims(**claim_overrides), private_key, algorithm="ES256", headers={"kid": "key-1"})


def _build_protected_client() -> TestClient:
    test_app = FastAPI()

    @test_app.get("/protected")
    def protected(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, str | None]:
        return {"id": user.id, "role": user.role, "email": user.email}

    return TestClient(test_app)


@pytest.fixture
def jwks_env(monkeypatch, ec_keys):
    _, public_key, _ = ec_keys
    monkeypatch.setenv("SUPABASE_URL", SUPABASE_URL)
    monkeypatch.setenv("SUPABASE_JWT_ALG", "ES256,RS256")
    monkeypatch.delenv("SUPABASE_JWT_SECRET", raising=False)

    fake_client = SimpleNamespace(get_signing_key_from_jwt=lambda _token: SimpleNamespace(key=public_key))
    monkeypatch.setattr(auth, "_get_jwk_client", lambda _url: fake_client)


def test_valid_jwt_via_jwks(jwks_env, ec_keys):
    private_key, _, _ = ec_keys
    user_id = str(uuid4())
    token = _make_es256_token(private_key, sub=user_id, email="researcher@example.edu")

    response = _build_protected_client().get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json() == {"id": user_id, "role": "authenticated", "email": "researcher@example.edu"}


def test_expired_jwt_rejected(jwks_env, ec_keys):
    private_key, _, _ = ec_keys
    expired = int((datetime.now(UTC) - timedelta(minutes=5)).timestamp())
    token = _make_es256_token(private_key, exp=expired)

    response = _build_protected_client().get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "TOKEN_EXPIRED"
    assert token not in response.text


def test_invalid_signature_rejected(jwks_env, ec_keys):
    _, _, other_private_key = ec_keys
    token = _make_es256_token(other_private_key)

    response = _build_protected_client().get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "INVALID_SIGNATURE"
    assert token not in response.text


def test_wrong_issuer_rejected(jwks_env, ec_keys):
    private_key, _, _ = ec_keys
    token = _make_es256_token(private_key, iss="https://other.supabase.co/auth/v1")

    response = _build_protected_client().get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "INVALID_CLAIMS"


def test_wrong_audience_rejected(jwks_env, ec_keys):
    private_key, _, _ = ec_keys
    token = _make_es256_token(private_key, aud="service_role")

    response = _build_protected_client().get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "INVALID_CLAIMS"


def test_invalid_uuid_subject_rejected(jwks_env, ec_keys):
    private_key, _, _ = ec_keys
    token = _make_es256_token(private_key, sub="not-a-uuid")

    response = _build_protected_client().get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "INVALID_SUBJECT"


def test_anonymous_user_rejected(jwks_env, ec_keys):
    private_key, _, _ = ec_keys
    token = _make_es256_token(private_key, is_anonymous=True)

    response = _build_protected_client().get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "ANONYMOUS_USER_FORBIDDEN"


def test_unauthorized_role_rejected(jwks_env, ec_keys):
    private_key, _, _ = ec_keys
    token = _make_es256_token(private_key, role="anon")

    response = _build_protected_client().get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "FORBIDDEN_ROLE"


@pytest.mark.parametrize(
    ("headers", "expected_code"),
    [
        ({}, "MISSING_AUTH_HEADER"),
        ({"Authorization": ""}, "MISSING_AUTH_HEADER"),
        ({"Authorization": "Token abc"}, "MALFORMED_AUTH_HEADER"),
        ({"Authorization": "Bearer"}, "MALFORMED_AUTH_HEADER"),
        ({"Authorization": "Bearer a b"}, "MALFORMED_AUTH_HEADER"),
    ],
)
def test_missing_or_malformed_authorization_header(jwks_env, headers, expected_code):
    response = _build_protected_client().get("/protected", headers=headers)

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == expected_code


def test_jwks_retrieval_failure_does_not_fallback_to_hs256(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", SUPABASE_URL)
    monkeypatch.setenv("SUPABASE_JWT_ALG", "ES256,RS256")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", HS256_SECRET)

    def fail_jwks(_token):
        raise jwt.PyJWKClientConnectionError("network error")

    monkeypatch.setattr(auth, "_get_jwk_client", lambda _url: SimpleNamespace(get_signing_key_from_jwt=fail_jwks))
    hs_token = jwt.encode(_make_claims(), HS256_SECRET, algorithm="HS256")

    response = _build_protected_client().get("/protected", headers={"Authorization": f"Bearer {hs_token}"})

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "JWKS_UNAVAILABLE"
    assert HS256_SECRET not in response.text


def test_explicit_hs256_fallback(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", SUPABASE_URL)
    monkeypatch.setenv("SUPABASE_JWT_ALG", "HS256")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", HS256_SECRET)
    user_id = str(uuid4())
    token = jwt.encode(_make_claims(sub=user_id), HS256_SECRET, algorithm="HS256")

    response = _build_protected_client().get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json()["id"] == user_id


def test_load_dotenv_file_preserves_existing_env(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text('# comment\nSUPABASE_URL="https://from-file.supabase.co"\nSUPABASE_JWT_ALG=ES256\n', encoding="utf-8")
    monkeypatch.setenv("SUPABASE_URL", "https://from-env.supabase.co")
    monkeypatch.delenv("SUPABASE_JWT_ALG", raising=False)

    load_dotenv_file(env_file)

    assert auth.get_settings().supabase_url == "https://from-env.supabase.co"
    assert auth.get_settings().supabase_jwt_algs == ("ES256",)


def test_jwt_small_clock_skew_leeway_accepted(jwks_env, ec_keys):
    private_key, _, _ = ec_keys
    now = datetime.now(UTC)
    slight_future = int((now + timedelta(seconds=3)).timestamp())
    far_future = int((now + timedelta(seconds=30)).timestamp())

    ok_token = _make_es256_token(private_key, iat=slight_future, nbf=slight_future)
    too_early_token = _make_es256_token(private_key, iat=far_future, nbf=far_future)

    client = _build_protected_client()
    assert client.get("/protected", headers={"Authorization": f"Bearer {ok_token}"}).status_code == 200
    assert client.get("/protected", headers={"Authorization": f"Bearer {too_early_token}"}).status_code == 401
