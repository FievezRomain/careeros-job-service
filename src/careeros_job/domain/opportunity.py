import re
import unicodedata
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    computed_field,
    field_validator,
    model_validator,
)

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Employer = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Description = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10_000)
]
SourceReference = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2_000)
]
_WHITESPACE = re.compile(r"\s+")


def normalize_display_text(value: str) -> str:
    return _WHITESPACE.sub(" ", unicodedata.normalize("NFKC", value)).strip()


def normalize_identity_text(value: str) -> str:
    return normalize_display_text(value).casefold()


class OpportunityOwner(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    account_id: UUID
    tenant_id: UUID


class ManualOpportunityDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    title: Title
    employer: Employer
    description: Description
    source_reference: SourceReference = Field(alias="sourceReference")
    raw_source: str = Field(alias="rawSource", min_length=1, max_length=100_000)
    force_separate: bool = Field(default=False, alias="forceSeparate")

    @field_validator("raw_source")
    @classmethod
    def require_source_wording(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("rawSource must contain source wording")
        return value

    def normalized(self) -> ManualOpportunityDraft:
        return self.model_copy(
            update={
                "title": normalize_display_text(self.title),
                "employer": normalize_display_text(self.employer),
                "description": normalize_display_text(self.description),
            }
        )


class SourceProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    kind: Literal["manual"] = "manual"
    reference: SourceReference
    raw_text: str = Field(alias="rawText", min_length=1, max_length=100_000)
    captured_at: datetime = Field(alias="capturedAt")


class ObservedSourceProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    source_id: str = Field(alias="sourceId", min_length=1, max_length=200)
    external_identifier: str = Field(alias="externalIdentifier", min_length=1, max_length=500)
    reference: SourceReference
    raw_text: str = Field(alias="rawText", min_length=1, max_length=100_000)
    observed_at: datetime = Field(alias="observedAt")
    last_seen_at: datetime = Field(alias="lastSeenAt")


class DiscoveredSourceProvenance(ObservedSourceProvenance):
    kind: Literal["greenhouse"]


class WebSourceProvenance(ObservedSourceProvenance):
    kind: Literal["open_web"] = "open_web"
    original_reference: SourceReference = Field(alias="originalReference")
    retrieval_provider: str | None = Field(default=None, alias="retrievalProvider")


class OpportunityEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    stated_fields: tuple[str, ...] = Field(
        default=("title", "employer", "description"), alias="statedFields"
    )
    inferred_fields: tuple[str, ...] = Field(default=(), alias="inferredFields")
    unknown_fields: tuple[str, ...] = Field(
        default=("location", "contractType", "workMode"), alias="unknownFields"
    )


CadenceUnit = Literal["remote_days_per_week", "onsite_days_per_month"]


class HybridCadenceEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    unit: CadenceUnit
    days: int = Field(strict=True, ge=0, le=31)
    statement: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def validate_weekly_days(self) -> HybridCadenceEvidence:
        if self.unit == "remote_days_per_week" and self.days > 7:
            raise ValueError("weekly remote cadence cannot exceed seven days")
        return self


_CADENCE_WORDING: tuple[tuple[CadenceUnit, str], ...] = (
    ("remote_days_per_week", r"remote days? per week|jours? de télétravail par semaine"),
    ("onsite_days_per_month", r"on[- ]?site days? per month|jours? sur site par mois"),
)
_CADENCE_STATEMENTS = {
    unit: re.compile(
        rf"(?:^|[.!?;]\s+)\s*(?P<statement>(?P<days>\d{{1,2}})\s+(?:{body}))(?=\s*(?:[.!?;]|$))",
        re.I,
    )
    for unit, body in _CADENCE_WORDING
}


def stated_hybrid_cadences(description: str | None) -> tuple[HybridCadenceEvidence, ...]:
    if description is None:
        return ()
    evidence: list[HybridCadenceEvidence] = []
    for unit, pattern in _CADENCE_STATEMENTS.items():
        statements = tuple(pattern.finditer(description))
        counts = {int(match["days"]) for match in statements}
        if len(counts) != 1:
            continue
        days = counts.pop()
        if days <= (7 if unit == "remote_days_per_week" else 31):
            evidence.append(
                HybridCadenceEvidence(unit=unit, days=days, statement=statements[0]["statement"])
            )
    return tuple(evidence)


class Opportunity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    opportunity_id: UUID = Field(alias="opportunityId")
    group_id: UUID = Field(alias="groupId")
    version: int = Field(ge=1)
    title: Title
    employer: Employer | None
    description: Description | None
    location: str | None = Field(default=None, max_length=500)
    source: Annotated[
        SourceProvenance | DiscoveredSourceProvenance | WebSourceProvenance,
        Field(discriminator="kind"),
    ]
    source_access: Literal["full_text", "external_to_verify"] = Field(
        default="full_text", alias="sourceAccess"
    )
    status: Literal["active", "saved", "ignored", "expired", "applied"] = "active"
    evidence: OpportunityEvidence = Field(default_factory=OpportunityEvidence)
    hybrid_cadences: tuple[HybridCadenceEvidence, ...] = Field(
        default=(), alias="hybridCadences", max_length=2, exclude_if=lambda value: not value
    )
    created_at: datetime = Field(alias="createdAt")

    @computed_field(alias="resumeEligible")  # type: ignore[prop-decorator]
    @property
    def resume_eligible(self) -> bool:
        return self.source_access == "full_text" and self.description is not None
