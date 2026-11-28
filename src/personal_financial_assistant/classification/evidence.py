"""Selection of bounded transaction evidence for classification."""

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from personal_financial_assistant.infrastructure.models import (
    TransactionClassification,
    TransactionContext,
    TransactionObservation,
    TransactionOccurrence,
    occurrence_observation,
)
from personal_financial_assistant.rules import (
    MerchantResolved,
    normalize_description,
    snapshot_rules_in_session,
)
from personal_financial_assistant.transactions import OccurrenceNotFound

from .types import EvidenceSnapshot


@dataclass(frozen=True)
class HistoryCandidate:
    occurrence_id: int
    transaction_date: date
    merchant_id: int | None
    descriptions: tuple[str | None, ...] = field(repr=False)


def _descriptions(candidate: HistoryCandidate) -> frozenset[str]:
    return frozenset(
        normalized
        for value in candidate.descriptions
        if value is not None and (normalized := normalize_description(value))
    )


def select_history(
    target: HistoryCandidate, candidates: Sequence[HistoryCandidate]
) -> tuple[HistoryCandidate, ...]:
    """Select the most recent other occurrences by current merchant or description."""
    descriptions: frozenset[str] = (
        _descriptions(target) if target.merchant_id is None else frozenset()
    )
    matches = (
        candidate
        for candidate in candidates
        if candidate.occurrence_id != target.occurrence_id
        and (
            candidate.merchant_id == target.merchant_id
            if target.merchant_id is not None
            else bool(descriptions & _descriptions(candidate))
        )
    )
    return tuple(
        sorted(
            matches,
            key=lambda item: (item.transaction_date, item.occurrence_id),
            reverse=True,
        )[:20]
    )


async def _observations(
    session: AsyncSession, occurrence_ids: Sequence[int]
) -> dict[int, list[TransactionObservation]]:
    rows = (
        await session.execute(
            select(occurrence_observation.c.occurrence_id, TransactionObservation)
            .join(
                TransactionObservation,
                TransactionObservation.id == occurrence_observation.c.observation_id,
            )
            .where(occurrence_observation.c.occurrence_id.in_(occurrence_ids))
            .order_by(occurrence_observation.c.occurrence_id, TransactionObservation.id)
        )
    ).all()
    result: dict[int, list[TransactionObservation]] = {
        item: [] for item in occurrence_ids
    }
    for occurrence_id, observation in rows:
        result[occurrence_id].append(observation)
    return result


def _candidate(
    occurrence: TransactionOccurrence,
    observations: Sequence[TransactionObservation],
    merchant_id: int | None,
) -> HistoryCandidate:
    return HistoryCandidate(
        occurrence.id,
        occurrence.transaction_date,
        merchant_id,
        tuple(
            value for item in observations for value in (item.operation, item.details)
        ),
    )


def _encode(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


async def build_evidence_in_session(
    session: AsyncSession, occurrence_id: int
) -> EvidenceSnapshot:
    """Build a consistent snapshot while the caller owns coordination and rule locks."""
    target = await session.get(TransactionOccurrence, occurrence_id)
    if target is None:
        raise OccurrenceNotFound("Transaction occurrence not found")
    target_rules = await snapshot_rules_in_session(session, occurrence_id)
    target_merchant = (
        target_rules.merchant.merchant_id
        if isinstance(target_rules.merchant, MerchantResolved)
        else None
    )
    target_observations = (await _observations(session, [occurrence_id]))[occurrence_id]
    target_candidate = _candidate(target, target_observations, target_merchant)

    history: list[TransactionOccurrence] = []
    observation_map: dict[int, list[TransactionObservation]] = {
        occurrence_id: target_observations
    }
    last_date: date | None = None
    last_id: int | None = None
    if target_merchant is not None or _descriptions(target_candidate):
        while len(history) < 20:
            query = (
                select(TransactionOccurrence)
                .where(TransactionOccurrence.id != occurrence_id)
                .order_by(
                    TransactionOccurrence.transaction_date.desc(),
                    TransactionOccurrence.id.desc(),
                )
                .limit(100)
            )
            if last_date is not None and last_id is not None:
                query = query.where(
                    or_(
                        TransactionOccurrence.transaction_date < last_date,
                        and_(
                            TransactionOccurrence.transaction_date == last_date,
                            TransactionOccurrence.id < last_id,
                        ),
                    )
                )
            page = list((await session.scalars(query)).all())
            if not page:
                break
            page_observations = await _observations(session, [item.id for item in page])
            candidates: list[HistoryCandidate] = []
            for item in page:
                merchant_id = None
                if target_merchant is not None:
                    rules = await snapshot_rules_in_session(session, item.id)
                    if isinstance(rules.merchant, MerchantResolved):
                        merchant_id = rules.merchant.merchant_id
                candidates.append(
                    _candidate(item, page_observations[item.id], merchant_id)
                )
            matches = select_history(target_candidate, candidates)[: 20 - len(history)]
            by_id = {item.id: item for item in page}
            for candidate in matches:
                history.append(by_id[candidate.occurrence_id])
                observation_map[candidate.occurrence_id] = page_observations[
                    candidate.occurrence_id
                ]
            last_date, last_id = page[-1].transaction_date, page[-1].id

    occurrences = [target, *history]
    ids = [item.id for item in occurrences]
    rows = list(
        (
            await session.scalars(
                select(TransactionClassification).where(
                    TransactionClassification.occurrence_id.in_(ids)
                )
            )
        ).all()
    )
    classifications = {(item.occurrence_id, item.dimension): item for item in rows}
    context = await session.get(TransactionContext, occurrence_id)
    items: dict[str, str] = {}
    for occurrence in occurrences:
        items[f"occurrence:{occurrence.id}"] = _encode(
            {
                "id": occurrence.id,
                "date": occurrence.transaction_date.isoformat(),
                "amount_minor": occurrence.amount_minor,
                "currency": occurrence.currency,
                "booking_status": occurrence.booking_status,
                "reconciliation_state": occurrence.reconciliation_state,
            }
        )
        observations = observation_map[occurrence.id]
        items[f"observation-set:{occurrence.id}"] = _encode(
            {"available": bool(observations)}
        )
        for observation in observations:
            items[f"observation:{occurrence.id}:{observation.id}"] = _encode(
                {
                    "occurrence_id": occurrence.id,
                    "operation": observation.operation,
                    "details": observation.details,
                    "bank_category": observation.category,
                    "booking_status": observation.booking_status,
                }
            )
        for dimension in ("transaction_type", "category", "budget_treatment"):
            classification = classifications.get((occurrence.id, dimension))
            items[f"classification:{occurrence.id}:{dimension}"] = _encode(
                {
                    "value": classification.value
                    if classification is not None
                    else None,
                    "status": classification.status
                    if classification is not None
                    else None,
                    "source": classification.source
                    if classification is not None
                    else None,
                    "confidence": (
                        str(classification.confidence)
                        if classification is not None
                        and classification.confidence is not None
                        else None
                    ),
                }
            )
    items[f"annotation:{occurrence_id}"] = _encode(
        {"value": context.user_annotation if context is not None else None}
    )
    items[f"merchant:{occurrence_id}"] = _encode(
        {
            "status": target_rules.merchant.status,
            "id": target_merchant,
            "name": target_rules.merchant_name,
        }
    )
    items[f"rules:{occurrence_id}"] = target_rules.evidence
    return EvidenceSnapshot(items)
