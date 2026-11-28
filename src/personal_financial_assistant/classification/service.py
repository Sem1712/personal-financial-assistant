"""Atomic classification preparation and outcome persistence."""

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from personal_financial_assistant.infrastructure.models import (
    AIClassificationAttempt,
    AIClassificationWork,
    TransactionClassification,
    TransactionContext,
)
from personal_financial_assistant.rules import RuleSnapshot, snapshot_rules_in_session
from personal_financial_assistant.transactions import (
    EnrichmentUpdate,
    apply_enrichment_in_session,
)

from .conflicts import detect_conflicts
from .evidence import build_evidence_in_session
from .policy import disposition_for
from .types import (
    ClarificationOnly,
    ClassificationConflict,
    ClassificationItem,
    ClassificationOutcome,
    Dimension,
    Disposition,
    EvidenceSnapshot,
    Proposal,
)

_DIMENSIONS: tuple[Dimension, ...] = (
    "category",
    "transaction_type",
    "budget_treatment",
)


class ClassificationLeaseLost(Exception):
    """A late response no longer owns its attempt."""


class ClassificationStorageError(Exception):
    """A classification record could not be safely interpreted."""


@dataclass(frozen=True)
class PreparedDecision:
    rules: RuleSnapshot = field(repr=False)
    evidence: EvidenceSnapshot = field(repr=False)
    existing: dict[Dimension, str] = field(repr=False)
    previous_explanations: tuple[str | None, str | None] = field(repr=False)


async def prepare_decision(
    session: AsyncSession, occurrence_id: int
) -> PreparedDecision:
    """Capture current decisions and evidence under caller-owned coordination locks."""
    rules = await snapshot_rules_in_session(session, occurrence_id)
    evidence = await build_evidence_in_session(session, occurrence_id)
    existing: dict[Dimension, str] = {}
    for dimension in _DIMENSIONS:
        row = await session.get(TransactionClassification, (occurrence_id, dimension))
        if row is not None:
            existing[dimension] = row.value
    context = await session.get(TransactionContext, occurrence_id)
    explanations = (
        context.user_explanation if context is not None else None,
        context.ai_explanation if context is not None else None,
    )
    return PreparedDecision(rules, evidence, existing, explanations)


def _explanation(decision: Proposal) -> str:
    references = ", ".join(decision.evidence_refs)
    return (
        f"AI interpretation: {decision.reasoning}\n"
        f"Uncertainty: {decision.uncertainty}\n"
        f"Evidence: {references}"
    )


async def finish_attempt(
    session: AsyncSession,
    work: AIClassificationWork,
    attempt: AIClassificationAttempt,
    *,
    disposition: Disposition,
    prepared: PreparedDecision | None,
    decision: Proposal | ClarificationOnly | None = None,
    conflicts: tuple[ClassificationConflict, ...] = (),
    reason: str | None = None,
    error_code: str | None = None,
    current_evidence: EvidenceSnapshot | None = None,
) -> ClassificationItem:
    """Write one terminal outcome and any permitted enrichment in one transaction."""
    if work.current_attempt_id != attempt.id or attempt.disposition is not None:
        raise ClassificationLeaseLost("Classification attempt is no longer current")
    if prepared is None and (
        disposition != "failed"
        or error_code != "lease_expired"
        or decision is not None
        or conflicts
        or current_evidence is not None
    ):
        raise ClassificationStorageError("Classification evidence is missing")
    saved: list[Dimension] = []
    if disposition in ("confirmed", "provisional"):
        if not isinstance(decision, Proposal) or prepared is None:
            raise ClassificationStorageError("Classification proposal is missing")
        status = "confirmed" if disposition == "confirmed" else "provisional"
        patch: dict[str, object] = {"ai_explanation": _explanation(decision)}
        for dimension in _DIMENSIONS:
            if dimension not in prepared.existing:
                saved.append(dimension)
                patch[dimension] = {
                    "value": getattr(decision, dimension),
                    "status": status,
                    "source": "ai",
                    "confidence": decision.confidence,
                }
        await apply_enrichment_in_session(
            session, work.occurrence_id, EnrichmentUpdate.model_validate(patch)
        )
    references = tuple(
        reference for conflict in conflicts for reference in conflict.rule_references
    )
    outcome = ClassificationOutcome(
        disposition,
        decision,
        prepared.evidence if prepared is not None else None,
        reason,
        references,
        tuple(saved),
        error_code,
        current_evidence,
        conflicts,
    )
    attempt.finished_at = datetime.now(UTC)
    attempt.disposition = disposition
    attempt.confidence = (
        Decimal(decision.confidence) if isinstance(decision, Proposal) else None
    )
    attempt.outcome = {
        "disposition": disposition,
        "decision": decision.model_dump(mode="json") if decision is not None else None,
        "evidence": dict(prepared.evidence.items) if prepared is not None else None,
        "reason": reason,
        "conflicts": [asdict(conflict) for conflict in conflicts],
        "rule_references": [asdict(reference) for reference in references],
        "persisted_dimensions": list(saved),
        "error_code": error_code,
        "current_evidence": (
            dict(current_evidence.items) if current_evidence is not None else None
        ),
    }
    work.state = "failed" if disposition in ("failed", "rejected") else "completed"
    work.last_error_code = error_code if work.state == "failed" else None
    await session.flush()
    return ClassificationItem(
        work.occurrence_id, disposition, work.id, attempt.id, outcome
    )


async def finalize_decision(
    session: AsyncSession,
    work: AIClassificationWork,
    attempt: AIClassificationAttempt,
    prepared: PreparedDecision,
    decision: Proposal | ClarificationOnly,
) -> ClassificationItem:
    """Recheck the full evidence and persist only a current, validated decision."""
    if (
        work.current_attempt_id != attempt.id
        or attempt.disposition is not None
        or attempt.lease_expires_at <= datetime.now(UTC)
    ):
        raise ClassificationLeaseLost("Classification attempt is no longer current")
    current = await prepare_decision(session, work.occurrence_id)
    if attempt.lease_expires_at <= datetime.now(UTC):
        raise ClassificationLeaseLost("Classification attempt is no longer current")
    if (
        current.evidence != prepared.evidence
        or current.previous_explanations != prepared.previous_explanations
    ):
        return await finish_attempt(
            session,
            work,
            attempt,
            disposition="review_required",
            prepared=prepared,
            decision=decision,
            reason="evidence_changed",
            current_evidence=current.evidence,
        )
    conflicts = detect_conflicts(current.rules, current.existing, decision)
    disposition = disposition_for(decision, has_conflict=bool(conflicts))
    return await finish_attempt(
        session,
        work,
        attempt,
        disposition=disposition,
        prepared=current,
        decision=decision,
        conflicts=conflicts,
        reason="conflicting_evidence" if conflicts else None,
    )
