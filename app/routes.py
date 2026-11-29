from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Query, Request, Response, status

from app.auth import AuthenticatedUser, get_current_user
from app.config import get_settings
from app.schemas import (
    GuestPreviewRequest,
    PreviewRequest,
    PreviewResponse,
    QuotaResponse,
    UserProfileResponse,
    VerificationHistoryDetail,
    VerificationHistoryListResponse,
)
from app.supabase import SupabaseClient, get_supabase_client
from app.usage import (
    fetch_daily_quota,
    fetch_user_profile,
    fetch_verification_history_detail,
    fetch_verification_history_list,
    remove_verification_history,
    run_authenticated_verification,
    run_guest_verification,
)


router = APIRouter(prefix="/api/v1")


@router.get("/me", response_model=UserProfileResponse)
async def get_me(
    user: AuthenticatedUser = Depends(get_current_user),
    supabase: SupabaseClient = Depends(get_supabase_client),
) -> UserProfileResponse:
    return await fetch_user_profile(user, supabase)


@router.get("/quota", response_model=QuotaResponse)
async def get_quota(
    user: AuthenticatedUser = Depends(get_current_user),
    supabase: SupabaseClient = Depends(get_supabase_client),
) -> QuotaResponse:
    return await fetch_daily_quota(user, supabase)


@router.get("/verifications/history", response_model=VerificationHistoryListResponse)
async def list_verification_history(
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0, le=10000),
    user: AuthenticatedUser = Depends(get_current_user),
    supabase: SupabaseClient = Depends(get_supabase_client),
) -> VerificationHistoryListResponse:
    return await fetch_verification_history_list(user, supabase, limit=limit, offset=offset)


@router.get("/verifications/{verification_id}", response_model=VerificationHistoryDetail)
async def get_verification_detail(
    verification_id: UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    supabase: SupabaseClient = Depends(get_supabase_client),
) -> VerificationHistoryDetail:
    return await fetch_verification_history_detail(str(verification_id), user, supabase)


@router.delete("/verifications/{verification_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_verification_detail(
    verification_id: UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    supabase: SupabaseClient = Depends(get_supabase_client),
) -> Response:
    await remove_verification_history(str(verification_id), user, supabase)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/verifications/preview", response_model=PreviewResponse)
async def preview(
    request: PreviewRequest,
    response: Response,
    user: AuthenticatedUser = Depends(get_current_user),
    supabase: SupabaseClient = Depends(get_supabase_client),
) -> PreviewResponse:
    async with httpx.AsyncClient(timeout=8.0) as client:
        return await run_authenticated_verification(request, user, client, supabase, response)


@router.post("/verifications/guest", response_model=PreviewResponse)
async def guest_preview(
    request: GuestPreviewRequest,
    http_request: Request,
    response: Response,
    supabase: SupabaseClient = Depends(get_supabase_client),
) -> PreviewResponse:
    settings = get_settings()
    async with httpx.AsyncClient(timeout=8.0) as client:
        return await run_guest_verification(request, http_request, response, client, supabase, settings)
