"""Occurrence-based merchant and category evaluation under rule and evidence locks."""

import json
from dataclasses import asdict, dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from personal_financial_assistant.infrastructure.models import (
    Merchant,
    OccurrenceEvidenceRevision,
    TransactionOccurrence,
    TransactionOverride,
)
from personal_financial_assistant.transactions import (
    ClassificationInput,
    EnrichmentUpdate,
    OccurrenceNotFound,
    apply_enrichment_in_session,
)

from .application import (
    category_candidates,
    merchant_candidates,
    prepare_application,
    prepare_merchant,
)
from .categories import select_category
from .conflicts import ReadOnlyConflict, inspect_application_conflicts
from .matching import resolve_merchant_matches
from .storage import rules_transaction
from .types import (
    CategoryApplied,
    CategoryDecision,
    CategoryOverride,
    EvaluationResult,
    MerchantDecision,
    MerchantResolved,
    RuleReference,
    validate_id,
)


@dataclass(frozen=True)
class ProtectedCategory:
    reference: RuleReference
    value: str = field(repr=False)


@dataclass(frozen=True)
class RuleSnapshot:
    """Current read-only rule decisions and source-labeled evaluation evidence."""

    merchant: MerchantDecision
    category: CategoryDecision
    merchant_name: str | None = field(repr=False)
    category_conflict_candidates: tuple[RuleReference, ...]
    blocked_conflicts: tuple[ReadOnlyConflict, ...]
    protected_categories: tuple[ProtectedCategory, ...]
    evidence: str = field(repr=False)


async def snapshot_rules_in_session(
    session: AsyncSession, occurrence_id: int
) -> RuleSnapshot:
    """Read current rules; caller must hold the coordination and rules configuration locks."""
    validate_id(occurrence_id)
    if await session.get(TransactionOccurrence, occurrence_id) is None:
        raise OccurrenceNotFound("Transaction occurrence not found")
    revision = await session.get(OccurrenceEvidenceRevision, occurrence_id)
    evidence_revision = revision.revision if revision is not None else 1
    fields, matching, match_candidates = await merchant_candidates(
        session, occurrence_id
    )
    match_conflicts = await inspect_application_conflicts(
        session, occurrence_id, evidence_revision, "merchant", match_candidates
    )
    blocked_matches = {item.ai_entry for item in match_conflicts}
    merchant = resolve_merchant_matches(
        [item for item in matching if item.reference not in blocked_matches]
    )
    merchant_id = (
        merchant.merchant_id if isinstance(merchant, MerchantResolved) else None
    )
    applicable, category_matches, category_rules = await category_candidates(
        session, fields, merchant_id
    )
    category_conflicts = await inspect_application_conflicts(
        session, occurrence_id, evidence_revision, "category", category_matches
    )
    blocked_categories = {item.ai_entry for item in category_conflicts}
    override = await session.get(TransactionOverride, occurrence_id)
    selection = select_category(
        occurrence_id,
        override.category if override is not None else None,
        [item for item in applicable if item.reference not in blocked_categories],
    )
    merchant_ids = {
        candidate_merchant
        for candidate in (*match_candidates, *category_matches)
        for candidate_merchant in candidate.merchant_ids
    }
    if merchant_id is not None:
        merchant_ids.add(merchant_id)
    merchants = list(
        (
            await session.scalars(
                select(Merchant)
                .where(Merchant.id.in_(merchant_ids))
                .order_by(Merchant.id)
            )
        ).all()
    )
    merchant_name = next(
        (item.canonical_name for item in merchants if item.id == merchant_id), None
    )
    conflicts = (*match_conflicts, *category_conflicts)
    evidence = json.dumps(
        {
            "evidence_revision": evidence_revision,
            "matching_candidates": [asdict(item) for item in match_candidates],
            "matching_rules": [asdict(item) for item in matching],
            "category_candidates": [asdict(item) for item in category_matches],
            "category_rules": [asdict(item) for item in category_rules],
            "merchants": [
                {
                    "id": item.id,
                    "name": item.canonical_name,
                    "revision": item.revision,
                    "enabled_revision": item.enabled_revision,
                    "enabled": item.enabled,
                }
                for item in merchants
            ],
            "override": (
                {"category": override.category, "revision": override.revision}
                if override is not None
                else None
            ),
            "merchant_decision": asdict(merchant),
            "category_decision": asdict(selection.decision),
            "category_conflict_candidates": [
                asdict(item) for item in selection.conflict_candidates
            ],
            "blocked_conflicts": [asdict(item) for item in conflicts],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return RuleSnapshot(
        merchant,
        selection.decision,
        merchant_name,
        selection.conflict_candidates,
        conflicts,
        tuple(
            ProtectedCategory(item.reference, item.category)
            for item in applicable
            if item.confirmed
        ),
        evidence,
    )


async def snapshot_rules(
    bind: AsyncEngine | AsyncConnection, occurrence_id: int
) -> RuleSnapshot:
    """Read current rule decisions without writing classifications or review records."""
    async with rules_transaction(bind) as session:
        return await snapshot_rules_in_session(session, occurrence_id)


async def identify_merchant(
    bind: AsyncEngine | AsyncConnection, occurrence_id: int
) -> MerchantDecision:
    """Identify a merchant without changing source evidence or classifications."""
    async with rules_transaction(bind, occurrence_id=occurrence_id) as session:
        return (await prepare_merchant(session, occurrence_id)).decision


async def evaluate_in_session(
    session: AsyncSession, occurrence_id: int
) -> EvaluationResult:
    """Evaluate under caller-owned configuration and occurrence locks."""
    result = (await prepare_application(session, occurrence_id)).result
    await apply_evaluation_in_session(session, result)
    return result


async def apply_evaluation_in_session(
    session: AsyncSession, result: EvaluationResult
) -> None:
    """Apply a prepared decision in its original locked transaction."""
    decision = result.category
    if isinstance(decision, CategoryOverride):
        classification = ClassificationInput(
            value=decision.value, source="user", status="confirmed", confidence=None
        )
    elif isinstance(decision, CategoryApplied):
        classification = ClassificationInput(
            value=decision.value, source="rule", status=decision.status, confidence=None
        )
    else:
        classification = None
    if classification is not None:
        await apply_enrichment_in_session(
            session, result.occurrence_id, EnrichmentUpdate(category=classification)
        )


async def evaluate_rules(
    bind: AsyncEngine | AsyncConnection, occurrence_id: int
) -> EvaluationResult:
    """Evaluate one occurrence atomically with per-occurrence AI safeguards."""
    async with rules_transaction(bind, occurrence_id=occurrence_id) as session:
        return await evaluate_in_session(session, occurrence_id)
