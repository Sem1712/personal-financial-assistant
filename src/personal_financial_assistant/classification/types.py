"""Provider-independent classification contracts.

Decision responses and evidence contain sensitive financial information and must
not be logged. A validated response is still a proposal, not a financial fact.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from personal_financial_assistant.rules import RuleReference


@dataclass(frozen=True)
class EvidenceSnapshot:
    """Source-labeled evidence indexed by identifiers scoped to this decision."""

    items: Mapping[str, str] = field(repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "items", MappingProxyType(dict(self.items)))


class DecisionProvider(Protocol):
    async def decide(self, evidence: EvidenceSnapshot) -> object:
        """Return an untrusted structured response for application validation."""
        ...


class InvalidDecision(ValueError):
    """A provider response failed validation without exposing its contents."""

    def __init__(
        self,
        code: Literal[
            "invalid_shape",
            "unknown_evidence",
            "missing_clarification",
            "invalid_domain",
        ],
    ) -> None:
        self.code = code
        super().__init__(f"Invalid decision: {code}")


def _require_nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("Blank field")
    return value


class Contradiction(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, revalidate_instances="always"
    )

    explanation: str = Field(min_length=1, repr=False)
    evidence_refs: tuple[str, ...] = Field(min_length=1, repr=False)

    _nonblank = field_validator("explanation")(_require_nonblank)


class Proposal(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, revalidate_instances="always"
    )

    kind: Literal["proposal"]
    category: str = Field(min_length=1, repr=False)
    transaction_type: str = Field(min_length=1, repr=False)
    budget_treatment: str = Field(min_length=1, repr=False)
    confidence: str = Field(repr=False)
    reasoning: str = Field(min_length=1, repr=False)
    uncertainty: str = Field(min_length=1, repr=False)
    evidence_refs: tuple[str, ...] = Field(min_length=1, repr=False)
    contradictions: tuple[Contradiction, ...] = Field(repr=False)
    clarification_needed: str | None = Field(default=None, repr=False)

    _nonblank = field_validator(
        "category", "transaction_type", "budget_treatment", "reasoning", "uncertainty"
    )(_require_nonblank)

    @field_validator("clarification_needed")
    @classmethod
    def valid_clarification(cls, value: str | None) -> str | None:
        return _require_nonblank(value) if value is not None else None

    @field_validator("confidence")
    @classmethod
    def valid_confidence(cls, value: str) -> str:
        if (
            re.fullmatch(r"(?:0|[1-9][0-9]{0,2})(?:\.[0-9]{1,2})?", value) is None
            or Decimal(value) > 100
        ):
            raise ValueError("Invalid confidence")
        return value


class ClarificationOnly(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, revalidate_instances="always"
    )

    kind: Literal["clarification_only"]
    reason: str = Field(min_length=1, repr=False)
    clarification_needed: str = Field(min_length=1, repr=False)
    evidence_refs: tuple[str, ...] = Field(default=(), repr=False)

    _nonblank = field_validator("reason", "clarification_needed")(_require_nonblank)


Decision = Annotated[Proposal | ClarificationOnly, Field(discriminator="kind")]
_decision_adapter = TypeAdapter(Decision)

Disposition = Literal[
    "confirmed",
    "provisional",
    "clarification_required",
    "review_required",
    "rejected",
    "failed",
    "not_eligible",
]
WorkState = Literal["awaiting_rules", "ready", "running", "completed", "failed"]
Dimension = Literal["category", "transaction_type", "budget_treatment"]


@dataclass(frozen=True)
class ClassificationConflict:
    reason: Literal[
        "merchant_conflict",
        "category_conflict",
        "blocked_rule_conflict",
        "existing_value_conflict",
        "override_conflict",
        "protected_rule_conflict",
        "provider_contradiction",
    ]
    dimensions: tuple[Dimension, ...] = ()
    rule_references: tuple[RuleReference, ...] = ()
    evidence_refs: tuple[str, ...] = field(default=(), repr=False)
    explanation: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ClassificationOutcome:
    disposition: Disposition
    decision: Proposal | ClarificationOnly | None = field(default=None, repr=False)
    evidence: EvidenceSnapshot | None = field(default=None, repr=False)
    reason: str | None = field(default=None, repr=False)
    rule_references: tuple[RuleReference, ...] = ()
    persisted_dimensions: tuple[Dimension, ...] = ()
    error_code: str | None = None
    current_evidence: EvidenceSnapshot | None = field(default=None, repr=False)
    conflicts: tuple[ClassificationConflict, ...] = field(default=(), repr=False)


class DecisionProviderError(Exception):
    """A provider reports an unavailable or otherwise failed decision."""


@dataclass(frozen=True)
class WorkRecord:
    id: UUID
    occurrence_id: int
    origin: Literal["new_import", "explicit"]
    state: WorkState
    import_correlation_id: UUID | None
    request_id: UUID | None
    current_attempt_id: UUID | None
    last_error_code: str | None
    outcome: ClassificationOutcome | None = field(default=None, repr=False)
    attempt_ids: tuple[UUID, ...] = ()
    attempts: tuple[ClassificationItem, ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class ClassificationItem:
    occurrence_id: int | None
    status: Disposition | Literal["unknown", "pending"]
    work_id: UUID | None = None
    attempt_id: UUID | None = None
    outcome: ClassificationOutcome | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ClassificationSummary:
    items: tuple[ClassificationItem, ...] = field(repr=False)


def validate_response(
    response: object, evidence: EvidenceSnapshot
) -> Proposal | ClarificationOnly:
    """Validate response shape and evidence references without exposing input."""
    try:
        decision = _decision_adapter.validate_python(response)
    except ValidationError:
        raise InvalidDecision("invalid_shape") from None
    refs = list(decision.evidence_refs)
    if isinstance(decision, Proposal):
        refs.extend(
            ref
            for contradiction in decision.contradictions
            for ref in contradiction.evidence_refs
        )
        if Decimal(decision.confidence) < 70 and not decision.clarification_needed:
            raise InvalidDecision("missing_clarification")
    if any(ref not in evidence.items for ref in refs):
        raise InvalidDecision("unknown_evidence")
    return decision
