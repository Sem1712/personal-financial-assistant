"""Durable and idempotent classification work coordination."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from personal_financial_assistant.infrastructure.database import (
    PinnedConnectionBusy,
    PinnedConnectionLost,
)
from personal_financial_assistant.infrastructure.model_client import (
    ModelConfigurationError,
    ModelResponseError,
    ModelTimeoutError,
    ModelTransportError,
)
from personal_financial_assistant.infrastructure.models import (
    AIClassificationAttempt,
    AIClassificationWork,
    RuleEvaluationWork,
    TransactionOccurrence,
)
from personal_financial_assistant.rules import (
    MAX_SELECTION,
    RuleReference,
    RulesCommitUnknown,
    RulesStorageError,
    retry_work,
    rules_transaction,
)
from personal_financial_assistant.transactions import OccurrenceNotFound

from .conflicts import detect_conflicts
from .service import (
    ClassificationLeaseLost,
    ClassificationStorageError,
    PreparedDecision,
    finalize_decision,
    finish_attempt,
    prepare_decision,
)
from .types import (
    ClassificationConflict,
    ClassificationItem,
    ClassificationOutcome,
    ClassificationSummary,
    DecisionProvider,
    DecisionProviderError,
    Dimension,
    Disposition,
    EvidenceSnapshot,
    InvalidDecision,
    WorkRecord,
    WorkState,
)
from .validation import validate_decision

type Database = AsyncEngine | AsyncConnection
_DISPOSITION = TypeAdapter(Disposition)
_EVIDENCE = TypeAdapter(dict[str, str])
_DIMENSIONS = TypeAdapter(tuple[Dimension, ...])
_REFERENCES = TypeAdapter(tuple[RuleReference, ...])
_CONFLICTS = TypeAdapter(tuple[ClassificationConflict, ...])
_WORK_STATE = TypeAdapter(WorkState)
_ORIGIN = TypeAdapter(Literal["new_import", "explicit"])
_LEASE_SECONDS = 150
_PROVIDER_TIMEOUT = 120


def _request_id(value: object) -> UUID:
    if not isinstance(value, UUID):
        raise TypeError("Invalid classification request")
    return value


@dataclass(frozen=True)
class _Claim:
    work_id: UUID
    attempt_id: UUID
    lease_token: UUID
    prepared: PreparedDecision = field(repr=False)


def _item(
    work: AIClassificationWork, attempt: AIClassificationAttempt | None
) -> ClassificationItem:
    if attempt is None or attempt.disposition is None:
        return ClassificationItem(
            work.occurrence_id,
            "pending",
            work.id,
            attempt.id if attempt is not None else work.current_attempt_id,
        )
    if attempt.outcome is None:
        raise ClassificationStorageError("Stored classification outcome is invalid")
    data = attempt.outcome
    try:
        disposition = _DISPOSITION.validate_python(attempt.disposition)
        error_code = data.get("error_code")
        evidence = (
            None
            if error_code == "lease_expired"
            else EvidenceSnapshot(
                _EVIDENCE.validate_python(data["evidence"], strict=True)
            )
        )
        raw_decision = data.get("decision")
        if raw_decision is not None and evidence is None:
            raise ValueError("Stored decision evidence is missing")
        decision = (
            validate_decision(raw_decision, evidence)
            if raw_decision is not None and evidence is not None
            else None
        )
        references = _REFERENCES.validate_python(data.get("rule_references", ()))
        dimensions = _DIMENSIONS.validate_python(data.get("persisted_dimensions", ()))
        conflicts = _CONFLICTS.validate_python(data.get("conflicts", ()))
        reason = data.get("reason")
        current_raw = data.get("current_evidence")
        current = (
            EvidenceSnapshot(_EVIDENCE.validate_python(current_raw, strict=True))
            if current_raw is not None
            else None
        )
        if reason is not None and not isinstance(reason, str):
            raise ValueError("Invalid reason")
        if error_code is not None and not isinstance(error_code, str):
            raise ValueError("Invalid error code")
        outcome = ClassificationOutcome(
            disposition,
            decision,
            evidence,
            reason,
            references,
            dimensions,
            error_code,
            current,
            conflicts,
        )
    except ValidationError, ValueError, KeyError, TypeError:
        raise ClassificationStorageError(
            "Stored classification outcome is invalid"
        ) from None
    return ClassificationItem(
        work.occurrence_id, disposition, work.id, attempt.id, outcome
    )


async def _current_item(
    session: AsyncSession, work: AIClassificationWork
) -> ClassificationItem:
    attempt = (
        await session.get(AIClassificationAttempt, work.current_attempt_id)
        if work.current_attempt_id is not None
        else None
    )
    return _item(work, attempt)


async def _record(session: AsyncSession, work: AIClassificationWork) -> WorkRecord:
    current = await _current_item(session, work)
    attempts = tuple(
        (
            await session.scalars(
                select(AIClassificationAttempt)
                .where(AIClassificationAttempt.work_id == work.id)
                .order_by(
                    AIClassificationAttempt.started_at, AIClassificationAttempt.id
                )
            )
        ).all()
    )
    try:
        origin = _ORIGIN.validate_python(work.origin)
        state = _WORK_STATE.validate_python(work.state)
    except ValidationError:
        raise ClassificationStorageError(
            "Stored classification work is invalid"
        ) from None
    return WorkRecord(
        work.id,
        work.occurrence_id,
        origin,
        state,
        work.import_correlation_id,
        work.request_id,
        work.current_attempt_id,
        work.last_error_code,
        current.outcome,
        tuple(attempt.id for attempt in attempts),
        tuple(_item(work, attempt) for attempt in attempts),
    )


async def inspect_classification_work(
    bind: Database,
    *,
    occurrence_ids: Sequence[int] | None = None,
    import_correlation_id: UUID | None = None,
    request_id: UUID | None = None,
) -> tuple[WorkRecord, ...]:
    """Inspect work and attempts by exactly one bounded selector."""
    if (
        sum(
            value is not None
            for value in (occurrence_ids, import_correlation_id, request_id)
        )
        != 1
    ):
        raise ValueError("Select exactly one classification work filter")
    if occurrence_ids is not None:
        selected = tuple(occurrence_ids)
        if (
            not selected
            or len(selected) > MAX_SELECTION
            or any(type(item) is not int or item <= 0 for item in selected)
            or len(set(selected)) != len(selected)
        ):
            raise ValueError("Invalid occurrence selection")
        query = select(AIClassificationWork).where(
            AIClassificationWork.occurrence_id.in_(selected)
        )
    elif import_correlation_id is not None:
        query = select(AIClassificationWork).where(
            AIClassificationWork.import_correlation_id
            == _request_id(import_correlation_id)
        )
    else:
        query = select(AIClassificationWork).where(
            AIClassificationWork.request_id == _request_id(request_id)
        )
    async with rules_transaction(bind) as session:
        rows = list(
            (
                await session.scalars(
                    query.order_by(
                        AIClassificationWork.occurrence_id, AIClassificationWork.id
                    )
                )
            ).all()
        )
        return tuple([await _record(session, row) for row in rows])


async def _start_attempt(
    session: AsyncSession, work: AIClassificationWork
) -> _Claim | ClassificationItem:
    prepared = await prepare_decision(session, work.occurrence_id)
    token = uuid4()
    attempt = AIClassificationAttempt(
        id=uuid4(),
        work_id=work.id,
        occurrence_id=work.occurrence_id,
        lease_token=token,
        lease_expires_at=datetime.now(UTC) + timedelta(seconds=_LEASE_SECONDS),
    )
    session.add(attempt)
    work.current_attempt_id = attempt.id
    work.state = "running"
    work.last_error_code = None
    await session.flush()
    conflicts = detect_conflicts(prepared.rules, prepared.existing, None)
    if conflicts:
        return await finish_attempt(
            session,
            work,
            attempt,
            disposition="review_required",
            prepared=prepared,
            conflicts=conflicts,
            reason="deterministic_conflict",
        )
    if len(prepared.existing) == 3:
        return await finish_attempt(
            session,
            work,
            attempt,
            disposition="not_eligible",
            prepared=prepared,
            reason="already_classified",
        )
    return _Claim(work.id, attempt.id, token, prepared)


async def _claim_selected(
    bind: Database, occurrence_id: int, request_id: UUID
) -> _Claim | ClassificationItem:
    async with rules_transaction(bind) as session:
        work = await session.scalar(
            select(AIClassificationWork).where(
                AIClassificationWork.occurrence_id == occurrence_id,
                AIClassificationWork.request_id == request_id,
                AIClassificationWork.origin == "explicit",
            )
        )
        if work is not None:
            return await _current_item(session, work)
        if await session.get(TransactionOccurrence, occurrence_id) is None:
            raise OccurrenceNotFound("Transaction occurrence not found")
        work = AIClassificationWork(
            id=uuid4(),
            occurrence_id=occurrence_id,
            origin="explicit",
            request_id=request_id,
            state="ready",
        )
        session.add(work)
        return await _start_attempt(session, work)


async def _load_claim(
    session: AsyncSession, claim: _Claim
) -> tuple[AIClassificationWork, AIClassificationAttempt]:
    work = await session.get(AIClassificationWork, claim.work_id)
    attempt = await session.get(AIClassificationAttempt, claim.attempt_id)
    if (
        work is None
        or attempt is None
        or work.current_attempt_id != claim.attempt_id
        or attempt.lease_token != claim.lease_token
        or attempt.disposition is not None
        or attempt.lease_expires_at <= datetime.now(UTC)
    ):
        raise ClassificationLeaseLost("Classification attempt is no longer current")
    return work, attempt


async def _finish_failure(
    bind: Database,
    claim: _Claim,
    *,
    disposition: Disposition,
    error_code: str,
) -> ClassificationItem:
    async with rules_transaction(bind) as session:
        work, attempt = await _load_claim(session, claim)
        return await finish_attempt(
            session,
            work,
            attempt,
            disposition=disposition,
            prepared=claim.prepared,
            reason=error_code,
            error_code=error_code,
        )


async def _reconcile_claim(
    bind: Database, occurrence_id: int, claim: _Claim
) -> ClassificationItem:
    try:
        async with rules_transaction(bind) as session:
            work = await session.get(AIClassificationWork, claim.work_id)
            attempt = await session.get(AIClassificationAttempt, claim.attempt_id)
            if (
                work is None
                or attempt is None
                or work.occurrence_id != occurrence_id
                or attempt.work_id != claim.work_id
                or attempt.occurrence_id != occurrence_id
            ):
                return ClassificationItem(
                    occurrence_id, "unknown", claim.work_id, claim.attempt_id
                )
            if attempt.disposition is None and (
                work.current_attempt_id != attempt.id or work.state != "running"
            ):
                return ClassificationItem(
                    occurrence_id, "unknown", claim.work_id, claim.attempt_id
                )
            return _item(work, attempt)
    except (
        RulesStorageError,
        RulesCommitUnknown,
        PinnedConnectionBusy,
        PinnedConnectionLost,
        ClassificationStorageError,
        InvalidDecision,
    ):
        return ClassificationItem(
            occurrence_id, "unknown", claim.work_id, claim.attempt_id
        )


async def _run_claim(
    bind: Database, occurrence_id: int, claim: _Claim, provider: DecisionProvider
) -> ClassificationItem:
    try:
        async with asyncio.timeout(_PROVIDER_TIMEOUT):
            response = await provider.decide(claim.prepared.evidence)
        decision = validate_decision(response, claim.prepared.evidence)
    except InvalidDecision as error:
        try:
            return await _finish_failure(
                bind, claim, disposition="rejected", error_code=error.code
            )
        except ClassificationLeaseLost:
            return await _reconcile_claim(bind, occurrence_id, claim)
        except (
            RulesStorageError,
            RulesCommitUnknown,
            PinnedConnectionBusy,
            PinnedConnectionLost,
        ):
            return ClassificationItem(
                occurrence_id, "unknown", claim.work_id, claim.attempt_id
            )
    except (
        TimeoutError,
        ModelTransportError,
        ModelResponseError,
        ModelConfigurationError,
        DecisionProviderError,
    ) as error:
        if isinstance(error, ModelResponseError):
            disposition: Disposition = "rejected"
            error_code = "invalid_envelope"
        else:
            disposition = "failed"
            if isinstance(error, (TimeoutError, ModelTimeoutError)):
                error_code = "provider_timeout"
            elif isinstance(error, ModelConfigurationError):
                error_code = (
                    error.code
                    if error.code
                    in {
                        "provider_not_configured",
                        "provider_invalid_model_url",
                        "provider_invalid_model_name",
                        "provider_invalid_model_provider",
                        "provider_invalid_configuration",
                    }
                    else "provider_invalid_configuration"
                )
            elif isinstance(error, ModelTransportError):
                error_code = "provider_unavailable"
            else:
                error_code = "provider_failure"
        try:
            return await _finish_failure(
                bind, claim, disposition=disposition, error_code=error_code
            )
        except ClassificationLeaseLost:
            return await _reconcile_claim(bind, occurrence_id, claim)
        except (
            RulesStorageError,
            RulesCommitUnknown,
            PinnedConnectionBusy,
            PinnedConnectionLost,
        ):
            return ClassificationItem(
                occurrence_id, "unknown", claim.work_id, claim.attempt_id
            )
    try:
        async with rules_transaction(bind) as session:
            work, attempt = await _load_claim(session, claim)
            return await finalize_decision(
                session, work, attempt, claim.prepared, decision
            )
    except ClassificationLeaseLost:
        return await _reconcile_claim(bind, occurrence_id, claim)
    except RulesCommitUnknown, PinnedConnectionBusy, PinnedConnectionLost:
        return ClassificationItem(
            occurrence_id, "unknown", claim.work_id, claim.attempt_id
        )
    except RulesStorageError:
        try:
            return await _finish_failure(
                bind, claim, disposition="failed", error_code="storage_rollback"
            )
        except ClassificationLeaseLost:
            return await _reconcile_claim(bind, occurrence_id, claim)
        except (
            RulesStorageError,
            RulesCommitUnknown,
            PinnedConnectionBusy,
            PinnedConnectionLost,
        ):
            return ClassificationItem(
                occurrence_id, "unknown", claim.work_id, claim.attempt_id
            )


async def classify_selected(
    bind: Database,
    occurrence_ids: Sequence[int],
    request_id: UUID,
    provider: DecisionProvider,
) -> ClassificationSummary:
    """Classify a bounded selection once per caller-supplied request identity."""
    ids = tuple(occurrence_ids)
    if (
        not ids
        or len(ids) > MAX_SELECTION
        or any(type(item) is not int or item <= 0 for item in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("Invalid classification request")
    request_id = _request_id(request_id)
    results: list[ClassificationItem] = []
    for occurrence_id in ids:
        try:
            claim = await _claim_selected(bind, occurrence_id, request_id)
        except OccurrenceNotFound:
            results.append(
                ClassificationItem(
                    occurrence_id,
                    "failed",
                    outcome=ClassificationOutcome(
                        "failed", error_code="occurrence_not_found"
                    ),
                )
            )
            continue
        except (
            RulesStorageError,
            RulesCommitUnknown,
            PinnedConnectionBusy,
            PinnedConnectionLost,
        ):
            results.append(ClassificationItem(occurrence_id, "unknown"))
            continue
        results.append(
            await _run_claim(bind, occurrence_id, claim, provider)
            if isinstance(claim, _Claim)
            else claim
        )
    return ClassificationSummary(tuple(results))


class ClassificationWorkNotFound(Exception):
    """A requested classification work item does not exist."""


async def _claim_existing(bind: Database, work_id: UUID) -> _Claim | ClassificationItem:
    async with rules_transaction(bind) as session:
        work = await session.get(AIClassificationWork, work_id)
        if work is None:
            raise ClassificationWorkNotFound("Classification work not found")
        if work.state == "completed":
            return await _current_item(session, work)
        if work.state == "awaiting_rules":
            rule_work = await session.get(RuleEvaluationWork, work.occurrence_id)
            if rule_work is None or rule_work.state != "completed":
                return await _current_item(session, work)
        if work.state == "running":
            if work.current_attempt_id is None:
                raise ClassificationStorageError(
                    "Running classification work has no attempt"
                )
            attempt = await session.get(
                AIClassificationAttempt, work.current_attempt_id
            )
            if attempt is None or attempt.disposition is not None:
                raise ClassificationStorageError(
                    "Running classification attempt is invalid"
                )
            if attempt.lease_expires_at > datetime.now(UTC):
                return await _current_item(session, work)
            await finish_attempt(
                session,
                work,
                attempt,
                disposition="failed",
                prepared=None,
                reason="lease_expired",
                error_code="lease_expired",
            )
        return await _start_attempt(session, work)


async def retry_classification_work(
    bind: Database, work_ids: Sequence[UUID], provider: DecisionProvider
) -> ClassificationSummary:
    """Inspect then explicitly retry failed, pending or expired classification work."""
    ids = tuple(work_ids)
    if not ids or len(ids) > MAX_SELECTION or len(set(ids)) != len(ids):
        raise ValueError("Invalid classification work selection")
    for work_id in ids:
        _request_id(work_id)
    records: dict[UUID, WorkRecord] = {}
    try:
        async with rules_transaction(bind) as session:
            for work_id in ids:
                work = await session.get(AIClassificationWork, work_id)
                if work is None:
                    raise ClassificationWorkNotFound("Classification work not found")
                records[work_id] = await _record(session, work)
    except (
        RulesStorageError,
        RulesCommitUnknown,
        PinnedConnectionBusy,
        PinnedConnectionLost,
    ):
        return ClassificationSummary(
            tuple(ClassificationItem(None, "unknown", work_id) for work_id in ids)
        )
    results: list[ClassificationItem] = []
    for work_id in ids:
        record = records[work_id]
        if record.state == "awaiting_rules":
            try:
                rule_result = await retry_work(bind, [record.occurrence_id])
            except (
                RulesStorageError,
                RulesCommitUnknown,
                PinnedConnectionBusy,
                PinnedConnectionLost,
            ):
                results.append(
                    ClassificationItem(record.occurrence_id, "unknown", work_id)
                )
                continue
            rule_item = rule_result.items[0]
            if rule_item.status not in ("completed", "already_completed"):
                status = "unknown" if rule_item.status == "unknown" else "pending"
                results.append(
                    ClassificationItem(record.occurrence_id, status, work_id)
                )
                continue
        try:
            claim = await _claim_existing(bind, work_id)
        except (
            RulesStorageError,
            RulesCommitUnknown,
            PinnedConnectionBusy,
            PinnedConnectionLost,
        ):
            results.append(ClassificationItem(record.occurrence_id, "unknown", work_id))
            continue
        results.append(
            await _run_claim(bind, record.occurrence_id, claim, provider)
            if isinstance(claim, _Claim)
            else claim
        )
    return ClassificationSummary(tuple(results))
