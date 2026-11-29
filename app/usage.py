import hashlib
import hmac
import ipaddress
import logging
import re
import secrets
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import HTTPException, Request, Response, status

from app.auth import AuthenticatedUser
from app.config import Settings
from app.schemas import (
    GuestPreviewRequest,
    PreviewRequest,
    PreviewResponse,
    QuotaResponse,
    UserProfileResponse,
    VerificationHistoryDetail,
    VerificationHistoryItem,
    VerificationHistoryListResponse,
)
from app.supabase import (
    SupabaseAuthError,
    SupabaseClient,
    SupabaseConfigError,
    SupabaseError,
    SupabaseUnavailableError,
)
from app.verification import verify


DAILY_QUOTA_LIMIT = 10


logger = logging.getLogger(__name__)

GUEST_COOKIE_NAME = "cmc_guest_trial"
_TOKEN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{24,64}$")
_GUEST_REASON_ERRORS: dict[str, tuple[str, str]] = {
    "cookie_used": ("GUEST_TRIAL_USED", "Guest trial has already been used."),
    "retry_limit_exceeded": ("GUEST_RETRY_LIMIT_EXCEEDED", "Guest retry limit exceeded."),
    "ip_limit_exceeded": ("GUEST_IP_LIMIT_EXCEEDED", "Guest trial limit reached for this network."),
    "ip_attempt_limit_exceeded": ("GUEST_IP_ATTEMPT_LIMIT_EXCEEDED", "Too many guest verification attempts from this network."),
}


def _http_error(
    status_code: int,
    code: str,
    detail: str,
    *,
    extra: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> HTTPException:
    body: dict[str, str] = {"detail": detail, "code": code}
    if extra:
        body.update(extra)
    return HTTPException(status_code=status_code, detail=body, headers=headers)


def _map_supabase_error(exc: SupabaseError) -> HTTPException:
    if isinstance(exc, SupabaseConfigError):
        return _http_error(status.HTTP_503_SERVICE_UNAVAILABLE, "SERVICE_MISCONFIGURED", "Backend service is not configured.")
    if isinstance(exc, SupabaseAuthError):
        return _http_error(status.HTTP_503_SERVICE_UNAVAILABLE, "DATABASE_AUTH_FAILED", "Database authorization failed.")
    if isinstance(exc, SupabaseUnavailableError):
        return _http_error(status.HTTP_503_SERVICE_UNAVAILABLE, "DATABASE_UNAVAILABLE", "Database service is temporarily unavailable.")
    return _http_error(status.HTTP_503_SERVICE_UNAVAILABLE, "DATABASE_UNAVAILABLE", "Database request failed.")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _next_utc_midnight() -> tuple[str, int]:
    now = _utc_now()
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    seconds = max(1, int((tomorrow - now).total_seconds()))
    return tomorrow.strftime("%Y-%m-%dT%H:%M:%SZ"), seconds


def _hmac_hex(secret: str, message: str) -> str:
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def parse_or_issue_guest_cookie(raw_cookie: str | None, secret: str) -> tuple[str, str]:
    """Return (signed_cookie_value, hmac_token_hash). Never trusts unsigned/client-chosen IDs."""
    if raw_cookie and "." in raw_cookie:
        token_id, provided_sig = raw_cookie.split(".", 1)
        if _TOKEN_ID_RE.fullmatch(token_id) and len(provided_sig) == 32:
            expected_sig = _hmac_hex(secret, f"cookie:{token_id}")[:32]
            if hmac.compare_digest(provided_sig, expected_sig):
                return raw_cookie, _hmac_hex(secret, f"hash:{token_id}")

    token_id = secrets.token_urlsafe(24)
    sig = _hmac_hex(secret, f"cookie:{token_id}")[:32]
    return f"{token_id}.{sig}", _hmac_hex(secret, f"hash:{token_id}")


def _parse_trusted_networks(entries: tuple[str, ...]) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for entry in entries:
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            logger.warning("invalid_trusted_proxy_entry")
    return networks


def _is_trusted_ip(candidate: str, networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    try:
        addr = ipaddress.ip_address(candidate)
    except ValueError:
        return False
    return any(addr in net for net in networks)


def _valid_ip(candidate: str) -> str | None:
    try:
        return str(ipaddress.ip_address(candidate.strip()))
    except ValueError:
        return None


def extract_client_ip(request: Request, trusted_proxy_ips: tuple[str, ...]) -> str:
    """Resolve client IP without trusting X-Forwarded-For unless immediate peer is a trusted proxy."""
    peer = request.client.host if request.client and request.client.host else ""
    if not peer:
        return "unknown"
    networks = _parse_trusted_networks(trusted_proxy_ips)
    if not networks or not _is_trusted_ip(peer, networks):
        return _valid_ip(peer) or peer

    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        hops = [part.strip() for part in forwarded.split(",") if part.strip()]
        for hop in reversed(hops):
            normalized = _valid_ip(hop)
            if normalized and not _is_trusted_ip(normalized, networks):
                return normalized
        # All forwarded hops were trusted proxies; fall back to leftmost valid hop.
        for hop in hops:
            normalized = _valid_ip(hop)
            if normalized:
                return normalized

    real_ip = _valid_ip(request.headers.get("x-real-ip", ""))
    return real_ip or _valid_ip(peer) or peer


async def run_authenticated_verification(
    request_body: PreviewRequest,
    user: AuthenticatedUser,
    metadata_client: httpx.AsyncClient,
    supabase: SupabaseClient,
    http_response: Response,
) -> PreviewResponse:
    try:
        reservation = await supabase.consume_daily_quota(user.id)
    except SupabaseError as exc:
        logger.warning("quota_reserve_failed", extra={"user_id": user.id, "reason": type(exc).__name__})
        raise _map_supabase_error(exc) from None

    if not reservation.allowed:
        reset_at, retry_after = _next_utc_midnight()
        raise _http_error(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "DAILY_QUOTA_EXCEEDED",
            "Daily verification quota exceeded.",
            extra={"reset_at": reset_at},
            headers={"Retry-After": str(retry_after)},
        )

    assert reservation.reservation_id is not None
    try:
        result = await verify(request_body.citation, metadata_client, request_body.style)
    except Exception:
        try:
            await supabase.refund_daily_quota(reservation.reservation_id, user.id)
        except SupabaseError as refund_exc:
            logger.error(
                "quota_refund_failed_on_error",
                extra={"user_id": user.id, "reservation_id": reservation.reservation_id, "reason": type(refund_exc).__name__},
            )
        raise

    if result.status == "verification_unavailable":
        try:
            await supabase.refund_daily_quota(reservation.reservation_id, user.id)
        except SupabaseError as exc:
            logger.error(
                "quota_refund_failed",
                extra={"user_id": user.id, "reservation_id": reservation.reservation_id, "reason": type(exc).__name__},
            )
        return result

    try:
        await supabase.insert_verification_history(
            user_id=user.id,
            style=request_body.style,
            result=result,
        )
        http_response.headers["X-History-Saved"] = "true"
    except (SupabaseError, ValueError) as exc:
        logger.error(
            "verification_history_write_failed",
            extra={"user_id": user.id, "status": result.status, "reason": type(exc).__name__},
        )
        http_response.headers["X-History-Saved"] = "false"

    return result


def _map_user_query_error(exc: SupabaseError) -> HTTPException:
    if isinstance(exc, SupabaseAuthError):
        if exc.status_code == status.HTTP_403_FORBIDDEN:
            return _http_error(status.HTTP_403_FORBIDDEN, "FORBIDDEN_DB_ACCESS", "Access denied by database policy.")
        return _http_error(
            status.HTTP_401_UNAUTHORIZED,
            "TOKEN_REJECTED",
            "Authentication token was rejected.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return _map_supabase_error(exc)


async def fetch_user_profile(user: AuthenticatedUser, supabase: SupabaseClient) -> UserProfileResponse:
    try:
        row = await supabase.get_profile(user_id=user.id, user_jwt=user.access_token)
    except SupabaseError as exc:
        logger.warning("profile_fetch_failed", extra={"user_id": user.id, "reason": type(exc).__name__})
        raise _map_user_query_error(exc) from None

    if not row:
        return UserProfileResponse(id=user.id, email=user.email)
    return UserProfileResponse(
        id=row.get("id", user.id),
        email=user.email,
        display_name=row.get("display_name"),
        created_at=row.get("created_at"),
        updated_at=row.get("updated_at"),
    )


async def fetch_daily_quota(user: AuthenticatedUser, supabase: SupabaseClient) -> QuotaResponse:
    today_utc = _utc_now().date().isoformat()
    try:
        used = await supabase.get_daily_quota_usage(
            user_id=user.id,
            quota_date=today_utc,
            user_jwt=user.access_token,
        )
    except SupabaseError as exc:
        logger.warning("quota_fetch_failed", extra={"user_id": user.id, "reason": type(exc).__name__})
        raise _map_user_query_error(exc) from None

    reset_at, _ = _next_utc_midnight()
    return QuotaResponse(
        used=used,
        remaining=max(0, DAILY_QUOTA_LIMIT - used),
        limit=DAILY_QUOTA_LIMIT,
        reset_at=reset_at,
    )


async def fetch_verification_history_list(
    user: AuthenticatedUser,
    supabase: SupabaseClient,
    *,
    limit: int,
    offset: int,
) -> VerificationHistoryListResponse:
    try:
        rows, has_more = await supabase.list_verification_history(
            user_id=user.id,
            user_jwt=user.access_token,
            limit=limit,
            offset=offset,
        )
    except SupabaseError as exc:
        logger.warning("history_list_failed", extra={"user_id": user.id, "reason": type(exc).__name__})
        raise _map_user_query_error(exc) from None

    items = [VerificationHistoryItem.model_validate(row) for row in rows]
    return VerificationHistoryListResponse(items=items, limit=limit, offset=offset, has_more=has_more)


async def fetch_verification_history_detail(
    verification_id: str,
    user: AuthenticatedUser,
    supabase: SupabaseClient,
) -> VerificationHistoryDetail:
    try:
        row = await supabase.get_verification_history_detail(
            verification_id=verification_id,
            user_id=user.id,
            user_jwt=user.access_token,
        )
    except SupabaseError as exc:
        logger.warning("history_detail_failed", extra={"user_id": user.id, "reason": type(exc).__name__})
        raise _map_user_query_error(exc) from None

    if not row:
        raise _http_error(status.HTTP_404_NOT_FOUND, "VERIFICATION_NOT_FOUND", "Verification record not found.")

    return VerificationHistoryDetail.model_validate({
        "id": row["id"],
        "citation_text": row["citation_text"],
        "style": row["style"],
        "status": row["status"],
        "match_score": row.get("match_score"),
        "input": row["parsed_input"],
        "best_match": row.get("best_match"),
        "comparison": row.get("comparison") or {},
        "reasons": row.get("reasons") or [],
        "identity_assessment": row.get("identity_assessment"),
        "metadata_assessment": row.get("metadata_assessment"),
        "created_at": row["created_at"],
    })


async def remove_verification_history(
    verification_id: str,
    user: AuthenticatedUser,
    supabase: SupabaseClient,
) -> None:
    try:
        deleted = await supabase.delete_verification_history(
            verification_id=verification_id,
            user_id=user.id,
            user_jwt=user.access_token,
        )
    except SupabaseError as exc:
        logger.warning("history_delete_failed", extra={"user_id": user.id, "reason": type(exc).__name__})
        raise _map_user_query_error(exc) from None

    if not deleted:
        raise _http_error(status.HTTP_404_NOT_FOUND, "VERIFICATION_NOT_FOUND", "Verification record not found.")


async def run_guest_verification(
    request_body: GuestPreviewRequest,
    http_request: Request,
    http_response: Response,
    metadata_client: httpx.AsyncClient,
    supabase: SupabaseClient,
    settings: Settings,
) -> PreviewResponse:
    if not settings.guest_hash_secret:
        logger.warning("guest_config_missing_hash_secret")
        raise _http_error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "SERVICE_MISCONFIGURED",
            "Guest verification is not configured.",
        )

    cookie_value, cookie_hash = parse_or_issue_guest_cookie(
        http_request.cookies.get(GUEST_COOKIE_NAME),
        settings.guest_hash_secret,
    )
    client_ip = extract_client_ip(http_request, settings.trusted_proxy_ips)
    ip_hash = _hmac_hex(settings.guest_hash_secret, f"ip:{client_ip}")

    try:
        reservation = await supabase.reserve_guest_trial(cookie_hash, ip_hash)
    except SupabaseError as exc:
        logger.warning("guest_reserve_failed", extra={"reason": type(exc).__name__})
        raise _map_supabase_error(exc) from None

    if not reservation.allowed:
        code, detail = _GUEST_REASON_ERRORS.get(
            reservation.reason,
            ("GUEST_TRIAL_LIMIT_EXCEEDED", "Guest verification limit exceeded."),
        )
        raise _http_error(status.HTTP_429_TOO_MANY_REQUESTS, code, detail)

    assert reservation.reservation_id is not None
    http_response.set_cookie(
        key=GUEST_COOKIE_NAME,
        value=cookie_value,
        max_age=settings.guest_cookie_max_age_seconds,
        httponly=True,
        secure=settings.guest_cookie_secure,
        samesite=settings.guest_cookie_samesite,
        path="/",
    )

    try:
        result = await verify(request_body.citation, metadata_client, request_body.style)
    except Exception:
        try:
            await supabase.refund_guest_trial(reservation.reservation_id)
        except SupabaseError as refund_exc:
            logger.error(
                "guest_refund_failed_on_error",
                extra={"reservation_id": reservation.reservation_id, "reason": type(refund_exc).__name__},
            )
        raise

    if result.status == "verification_unavailable":
        try:
            await supabase.refund_guest_trial(reservation.reservation_id)
        except SupabaseError as exc:
            logger.error(
                "guest_refund_failed",
                extra={"reservation_id": reservation.reservation_id, "reason": type(exc).__name__},
            )
    return result
