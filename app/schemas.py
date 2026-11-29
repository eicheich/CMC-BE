from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


CitationStyle = Literal["apa", "ieee", "mla", "chicago", "harvard", "vancouver"]


class PreviewRequest(BaseModel):
    citation: str = Field(min_length=1, max_length=2000)
    style: CitationStyle = "apa"

    @field_validator("citation")
    @classmethod
    def non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Citation must not be blank")
        return value


class GuestPreviewRequest(BaseModel):
    citation: str = Field(min_length=1, max_length=500)
    style: CitationStyle = "apa"

    @field_validator("citation")
    @classmethod
    def non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Citation must not be blank")
        return value


class Citation(BaseModel):
    raw_citation: str
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    doi: str | None = None


class Work(BaseModel):
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    doi: str | None = None
    source: Literal["crossref", "openalex"]
    source_url: str | None = None


class Comparison(BaseModel):
    title_similarity: float | None = None
    author_match: float | None = None
    year_match: bool | None = None
    doi_match: bool | None = None


class IdentityAssessmentResult(BaseModel):
    result: Literal["same", "different", "uncertain"]
    reason: str


class MetadataAssessmentResult(BaseModel):
    title: Literal["match", "mismatch", "unavailable"]
    authors: Literal["match", "mismatch", "unavailable"]
    year: Literal["match", "mismatch", "unavailable"]
    doi: Literal["match", "mismatch", "unavailable"]


class PreviewResponse(BaseModel):
    status: Literal["verified_match", "possible_match", "metadata_mismatch", "not_found", "verification_unavailable"]
    match_score: float | None = None
    input: Citation
    best_match: Work | None = None
    comparison: Comparison = Field(default_factory=Comparison)
    reasons: list[str] = Field(default_factory=list)
    identity_assessment: IdentityAssessmentResult | None = None
    metadata_assessment: MetadataAssessmentResult | None = None


class UserProfileResponse(BaseModel):
    id: UUID
    email: str | None = None
    display_name: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class QuotaResponse(BaseModel):
    used: int
    remaining: int
    limit: int
    reset_at: str


class VerificationHistoryItem(BaseModel):
    id: UUID
    citation_text: str
    style: CitationStyle
    status: Literal["verified_match", "possible_match", "metadata_mismatch", "not_found", "verification_unavailable"]
    match_score: float | None = None
    best_match: Work | None = None
    created_at: datetime


class VerificationHistoryListResponse(BaseModel):
    items: list[VerificationHistoryItem]
    limit: int
    offset: int
    has_more: bool


class VerificationHistoryDetail(BaseModel):
    id: UUID
    citation_text: str
    style: CitationStyle
    status: Literal["verified_match", "possible_match", "metadata_mismatch", "not_found", "verification_unavailable"]
    match_score: float | None = None
    input: Citation
    best_match: Work | None = None
    comparison: Comparison = Field(default_factory=Comparison)
    reasons: list[str] = Field(default_factory=list)
    identity_assessment: IdentityAssessmentResult | None = None
    metadata_assessment: MetadataAssessmentResult | None = None
    created_at: datetime
