import logging
from dataclasses import dataclass, field
from functools import lru_cache
from uuid import UUID

import jwt
from fastapi import Header, HTTPException, status

from app.config import SUPPORTED_ASYMMETRIC_ALGS, Settings, get_settings


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AuthenticatedUser:
    id: str
    role: str
    email: str | None = None
    access_token: str = field(default="", repr=False)


def _auth_error(status_code: int, code: str, detail: str) -> HTTPException:
    headers = {"WWW-Authenticate": "Bearer"} if status_code == status.HTTP_401_UNAUTHORIZED else None
    return HTTPException(
        status_code=status_code,
        detail={"detail": detail, "code": code},
        headers=headers,
    )


@lru_cache(maxsize=4)
def _get_jwk_client(jwks_url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(jwks_url, cache_jwk_set=True, lifespan=3600, timeout=5)


def _extract_bearer_token(authorization: str | None) -> str:
    if authorization is None or not authorization.strip():
        raise _auth_error(status.HTTP_401_UNAUTHORIZED, "MISSING_AUTH_HEADER", "Authorization header is required.")
    parts = authorization.strip().split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise _auth_error(status.HTTP_401_UNAUTHORIZED, "MALFORMED_AUTH_HEADER", "Malformed Bearer token.")
    return parts[1]


def _resolve_key_and_algs(token: str, settings: Settings) -> tuple[object, list[str]]:
    if not settings.supabase_url:
        logger.warning("auth_config_missing_supabase_url")
        raise _auth_error(status.HTTP_503_SERVICE_UNAVAILABLE, "AUTH_UNAVAILABLE", "Authentication service is not configured.")

    algs = settings.supabase_jwt_algs
    if not algs:
        raise _auth_error(status.HTTP_503_SERVICE_UNAVAILABLE, "AUTH_UNAVAILABLE", "Authentication algorithm is not configured.")

    if algs == ("HS256",):
        if not settings.supabase_jwt_secret:
            logger.warning("auth_config_missing_hs256_secret")
            raise _auth_error(status.HTTP_503_SERVICE_UNAVAILABLE, "AUTH_UNAVAILABLE", "Authentication service is not configured.")
        return settings.supabase_jwt_secret, ["HS256"]

    if any(alg not in SUPPORTED_ASYMMETRIC_ALGS for alg in algs):
        logger.warning("auth_config_unsupported_alg")
        raise _auth_error(status.HTTP_503_SERVICE_UNAVAILABLE, "AUTH_UNAVAILABLE", "Unsupported authentication algorithm configuration.")

    try:
        signing_key = _get_jwk_client(settings.jwks_url).get_signing_key_from_jwt(token)
        return signing_key.key, list(algs)
    except jwt.PyJWKClientConnectionError as exc:
        logger.warning("auth_jwks_connection_failed", extra={"reason": type(exc).__name__})
        raise _auth_error(status.HTTP_503_SERVICE_UNAVAILABLE, "JWKS_UNAVAILABLE", "Authentication keys are temporarily unavailable.") from None
    except jwt.PyJWKClientError:
        # Either the JWKS endpoint returned no matching key (e.g. empty HS256 JWKS) or kid was invalid.
        raise _auth_error(status.HTTP_401_UNAUTHORIZED, "INVALID_TOKEN", "Invalid authentication token.") from None
    except jwt.InvalidTokenError:
        raise _auth_error(status.HTTP_401_UNAUTHORIZED, "INVALID_TOKEN", "Invalid authentication token.") from None


def verify_supabase_jwt(token: str, settings: Settings | None = None) -> AuthenticatedUser:
    """Validate a Supabase access token using JWKS or explicit HS256 configuration."""
    cfg = settings or get_settings()
    key, allowed_algs = _resolve_key_and_algs(token, cfg)

    try:
        payload = jwt.decode(
            token,
            key,
            algorithms=allowed_algs,
            audience="authenticated",
            issuer=cfg.jwt_issuer,
            leeway=10,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
    except jwt.ExpiredSignatureError:
        raise _auth_error(status.HTTP_401_UNAUTHORIZED, "TOKEN_EXPIRED", "Authentication token has expired.") from None
    except jwt.InvalidSignatureError:
        raise _auth_error(status.HTTP_401_UNAUTHORIZED, "INVALID_SIGNATURE", "Invalid token signature.") from None
    except (jwt.InvalidIssuerError, jwt.InvalidAudienceError):
        raise _auth_error(status.HTTP_401_UNAUTHORIZED, "INVALID_CLAIMS", "Invalid token issuer or audience.") from None
    except jwt.InvalidTokenError:
        raise _auth_error(status.HTTP_401_UNAUTHORIZED, "INVALID_TOKEN", "Invalid authentication token.") from None

    if payload.get("is_anonymous") is True:
        raise _auth_error(status.HTTP_403_FORBIDDEN, "ANONYMOUS_USER_FORBIDDEN", "Anonymous users are not permitted.")
    if payload.get("role") != "authenticated":
        raise _auth_error(status.HTTP_403_FORBIDDEN, "FORBIDDEN_ROLE", "Insufficient authentication role.")

    try:
        user_id = str(UUID(str(payload["sub"])))
    except (ValueError, TypeError):
        raise _auth_error(status.HTTP_401_UNAUTHORIZED, "INVALID_SUBJECT", "Invalid token subject.") from None

    email = payload.get("email")
    return AuthenticatedUser(
        id=user_id,
        role="authenticated",
        email=email if isinstance(email, str) else None,
        access_token=token,
    )


def get_current_user(authorization: str | None = Header(default=None)) -> AuthenticatedUser:
    """FastAPI dependency that validates the Bearer JWT and returns the authenticated user."""
    token = _extract_bearer_token(authorization)
    return verify_supabase_jwt(token)
