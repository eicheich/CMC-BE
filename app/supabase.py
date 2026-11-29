from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.schemas import CitationStyle, PreviewResponse


class SupabaseError(RuntimeError):
    """Base error for Supabase REST/RPC integration."""


class SupabaseConfigError(SupabaseError):
    """Raised when required Supabase configuration is missing."""


class SupabaseUnavailableError(SupabaseError):
    """Raised on timeout, network failure, rate limit, or 5xx/missing RPC."""


class SupabaseAuthError(SupabaseError):
    """Raised when Supabase rejects credentials or JWT (401/403)."""

    def __init__(self, message: str, *, status_code: int = 401) -> None:
        super().__init__(message)
        self.status_code = status_code


class SupabaseWriteError(SupabaseError):
    """Raised when a table insert/update fails."""


@dataclass(frozen=True)
class QuotaReservation:
    allowed: bool
    reservation_id: str | None
    used_count: int
    remaining: int
    quota_date: str


@dataclass(frozen=True)
class GuestTrialReservation:
    allowed: bool
    reason: str
    reservation_id: str | None


def _first_row(payload: Any) -> dict[str, Any]:
    if isinstance(payload, list) and len(payload) == 1 and isinstance(payload[0], dict):
        return payload[0]
    if isinstance(payload, dict):
        return payload
    raise SupabaseUnavailableError("Unexpected Supabase RPC payload shape.")


class SupabaseClient:
    """Lightweight async PostgREST and RPC client built on httpx."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        self._settings = settings
        self._client = client

    def _base_url(self) -> str:
        if not self._settings.supabase_url:
            raise SupabaseConfigError("SUPABASE_URL is not configured.")
        return self._settings.supabase_url

    def _service_headers(self, *, prefer: str | None = None) -> dict[str, str]:
        secret = self._settings.supabase_secret_key
        if not secret:
            raise SupabaseConfigError("SUPABASE_SECRET_KEY is not configured.")
        headers = {
            "apikey": secret,
            "Content-Type": "application/json",
            "User-Agent": "CheckMyCitation/0.1",
        }
        # New opaque sb_secret_ keys must not be sent as Bearer JWTs; legacy JWT service_role keys use both.
        if secret.count(".") == 2:
            headers["Authorization"] = f"Bearer {secret}"
        if prefer:
            headers["Prefer"] = prefer
        return headers

    def _user_headers(self, user_jwt: str, *, prefer: str | None = None) -> dict[str, str]:
        publishable = self._settings.supabase_publishable_key
        if not publishable:
            raise SupabaseConfigError("SUPABASE_PUBLISHABLE_KEY is not configured.")
        if not user_jwt or (self._settings.supabase_secret_key and user_jwt == self._settings.supabase_secret_key):
            raise SupabaseAuthError("User access token is missing.")
        headers = {
            "apikey": publishable,
            "Authorization": f"Bearer {user_jwt}",
            "Content-Type": "application/json",
            "User-Agent": "CheckMyCitation/0.1",
        }
        if prefer:
            headers["Prefer"] = prefer
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str],
        json_body: Any = None,
        params: dict[str, str] | None = None,
        write_operation: bool = False,
    ) -> httpx.Response:
        url = f"{self._base_url()}{path}"
        try:
            response = await self._client.request(
                method,
                url,
                headers=headers,
                json=json_body,
                params=params,
            )
        except httpx.HTTPError as exc:
            if write_operation:
                raise SupabaseWriteError(type(exc).__name__) from None
            raise SupabaseUnavailableError(type(exc).__name__) from None

        if response.status_code in (401, 403):
            raise SupabaseAuthError(
                f"Supabase rejected request ({response.status_code}).",
                status_code=response.status_code,
            )
        if response.status_code == 429 or response.status_code >= 500:
            if write_operation:
                raise SupabaseWriteError(f"Supabase write error ({response.status_code}).")
            raise SupabaseUnavailableError(f"Supabase unavailable ({response.status_code}).")
        if response.status_code == 404:
            if write_operation:
                raise SupabaseWriteError("Supabase resource not found.")
            raise SupabaseUnavailableError("Supabase RPC or resource unavailable (404).")
        if response.status_code >= 400:
            if write_operation:
                raise SupabaseWriteError(f"Supabase rejected write ({response.status_code}).")
            raise SupabaseUnavailableError(f"Supabase request failed ({response.status_code}).")
        return response

    async def call_service_rpc(self, fn_name: str, params: dict[str, Any]) -> Any:
        """Invoke a backend-only RPC using service_role credentials (no automatic retries)."""
        response = await self._request(
            "POST",
            f"/rest/v1/rpc/{fn_name}",
            headers=self._service_headers(),
            json_body=params,
        )
        try:
            return response.json()
        except ValueError:
            raise SupabaseUnavailableError("Supabase RPC returned invalid JSON.") from None

    async def query_as_user(
        self,
        method: str,
        table: str,
        *,
        user_jwt: str,
        params: dict[str, str] | None = None,
        json_body: Any = None,
        prefer: str | None = None,
    ) -> Any:
        """Execute an RLS-enforced PostgREST request using the authenticated user's JWT."""
        response = await self._request(
            method,
            f"/rest/v1/{table}",
            headers=self._user_headers(user_jwt, prefer=prefer),
            json_body=json_body,
            params=params,
        )
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            raise SupabaseUnavailableError("Supabase returned invalid JSON.") from None

    async def consume_daily_quota(self, user_id: str) -> QuotaReservation:
        row = _first_row(await self.call_service_rpc("consume_daily_quota", {"p_user_id": user_id}))
        try:
            allowed = row["allowed"]
            used_count = row["used_count"]
            remaining = row["remaining"]
            quota_date = row["quota_date"]
            if not isinstance(allowed, bool) or type(used_count) is not int or type(remaining) is not int:
                raise TypeError("Invalid quota field types.")
            reservation_id = row.get("reservation_id")
            if allowed and (not isinstance(reservation_id, str) or not reservation_id):
                raise TypeError("Missing reservation_id for allowed quota.")
            return QuotaReservation(
                allowed=allowed,
                reservation_id=reservation_id if isinstance(reservation_id, str) else None,
                used_count=used_count,
                remaining=remaining,
                quota_date=str(quota_date),
            )
        except (KeyError, TypeError) as exc:
            raise SupabaseUnavailableError("Malformed quota RPC response.") from exc

    async def refund_daily_quota(self, reservation_id: str, user_id: str) -> bool:
        payload = await self.call_service_rpc(
            "refund_daily_quota",
            {"p_reservation_id": reservation_id, "p_user_id": user_id},
        )
        if not isinstance(payload, bool):
            raise SupabaseUnavailableError("Malformed quota refund RPC response.")
        return payload

    async def reserve_guest_trial(self, cookie_token_hash: str, ip_hash: str) -> GuestTrialReservation:
        row = _first_row(
            await self.call_service_rpc(
                "reserve_guest_trial",
                {"p_cookie_token_hash": cookie_token_hash, "p_ip_hash": ip_hash},
            )
        )
        try:
            allowed = row["allowed"]
            reason = row["reason"]
            reservation_id = row.get("reservation_id")
            if not isinstance(allowed, bool) or not isinstance(reason, str):
                raise TypeError("Invalid guest trial field types.")
            if allowed and (not isinstance(reservation_id, str) or not reservation_id):
                raise TypeError("Missing reservation_id for allowed guest trial.")
            return GuestTrialReservation(
                allowed=allowed,
                reason=reason,
                reservation_id=reservation_id if isinstance(reservation_id, str) else None,
            )
        except (KeyError, TypeError) as exc:
            raise SupabaseUnavailableError("Malformed guest trial RPC response.") from exc

    async def refund_guest_trial(self, reservation_id: str) -> bool:
        payload = await self.call_service_rpc("refund_guest_trial", {"p_reservation_id": reservation_id})
        if not isinstance(payload, bool):
            raise SupabaseUnavailableError("Malformed guest refund RPC response.")
        return payload

    async def insert_verification_history(
        self,
        *,
        user_id: str,
        style: CitationStyle,
        result: PreviewResponse,
    ) -> None:
        if result.status == "verification_unavailable":
            raise ValueError("verification_unavailable must not be persisted to verification_history.")
        score: float | None = None
        if result.match_score is not None:
            score = max(0.0, min(100.0, round(float(result.match_score), 2)))

        row = {
            "user_id": user_id,
            "citation_text": result.input.raw_citation,
            "style": style,
            "status": result.status,
            "match_score": score,
            "parsed_input": result.input.model_dump(mode="json"),
            "best_match": result.best_match.model_dump(mode="json") if result.best_match else None,
            "comparison": result.comparison.model_dump(mode="json"),
            "reasons": list(result.reasons),
            "identity_assessment": (
                result.identity_assessment.model_dump(mode="json") if result.identity_assessment else None
            ),
            "metadata_assessment": (
                result.metadata_assessment.model_dump(mode="json") if result.metadata_assessment else None
            ),
        }
        await self._request(
            "POST",
            "/rest/v1/verification_history",
            headers=self._service_headers(prefer="return=minimal"),
            json_body=row,
            write_operation=True,
        )

    def _ensure_rows(self, payload: Any) -> list[dict[str, Any]]:
        if not isinstance(payload, list) or not all(isinstance(item, dict) for item in payload):
            raise SupabaseUnavailableError("Unexpected Supabase list payload shape.")
        return payload

    async def get_profile(self, *, user_id: str, user_jwt: str) -> dict[str, Any] | None:
        rows = self._ensure_rows(
            await self.query_as_user(
                "GET",
                "profiles",
                user_jwt=user_jwt,
                params={
                    "select": "id,display_name,created_at,updated_at",
                    "id": f"eq.{user_id}",
                    "limit": "1",
                },
            )
        )
        return rows[0] if rows else None

    async def get_daily_quota_usage(self, *, user_id: str, quota_date: str, user_jwt: str) -> int:
        rows = self._ensure_rows(
            await self.query_as_user(
                "GET",
                "daily_usage_quotas",
                user_jwt=user_jwt,
                params={
                    "select": "used_count",
                    "user_id": f"eq.{user_id}",
                    "quota_date": f"eq.{quota_date}",
                    "limit": "1",
                },
            )
        )
        if not rows:
            return 0
        used = rows[0].get("used_count")
        if type(used) is not int:
            raise SupabaseUnavailableError("Unexpected daily_usage_quotas payload.")
        return max(0, min(10, used))

    async def list_verification_history(
        self,
        *,
        user_id: str,
        user_jwt: str,
        limit: int,
        offset: int,
    ) -> tuple[list[dict[str, Any]], bool]:
        rows = self._ensure_rows(
            await self.query_as_user(
                "GET",
                "verification_history",
                user_jwt=user_jwt,
                params={
                    "select": "id,citation_text,style,status,match_score,best_match,created_at",
                    "user_id": f"eq.{user_id}",
                    "order": "created_at.desc",
                    "limit": str(limit + 1),
                    "offset": str(offset),
                },
            )
        )
        has_more = len(rows) > limit
        return rows[:limit], has_more

    async def get_verification_history_detail(
        self,
        *,
        verification_id: str,
        user_id: str,
        user_jwt: str,
    ) -> dict[str, Any] | None:
        rows = self._ensure_rows(
            await self.query_as_user(
                "GET",
                "verification_history",
                user_jwt=user_jwt,
                params={
                    "select": "id,citation_text,style,status,match_score,parsed_input,best_match,comparison,reasons,identity_assessment,metadata_assessment,created_at",
                    "id": f"eq.{verification_id}",
                    "user_id": f"eq.{user_id}",
                    "limit": "1",
                },
            )
        )
        return rows[0] if rows else None

    async def delete_verification_history(
        self,
        *,
        verification_id: str,
        user_id: str,
        user_jwt: str,
    ) -> bool:
        rows = self._ensure_rows(
            await self.query_as_user(
                "DELETE",
                "verification_history",
                user_jwt=user_jwt,
                params={
                    "id": f"eq.{verification_id}",
                    "user_id": f"eq.{user_id}",
                    "select": "id",
                },
                prefer="return=representation",
            )
        )
        return len(rows) > 0


async def get_supabase_client() -> AsyncIterator[SupabaseClient]:
    """FastAPI dependency yielding a request-scoped SupabaseClient."""
    settings = get_settings()
    timeout = httpx.Timeout(settings.supabase_timeout_seconds)
    limits = httpx.Limits(max_connections=20, max_keepalive_connections=5)
    async with httpx.AsyncClient(timeout=timeout, limits=limits) as client:
        yield SupabaseClient(settings, client)
