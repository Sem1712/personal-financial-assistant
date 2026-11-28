import asyncio
import json
from collections.abc import Awaitable, Callable
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from personal_financial_assistant.classification import (
    ClassificationSummary,
    EvidenceSnapshot,
    classify_selected,
    inspect_classification_work,
    retry_classification_work,
    service,
)
from personal_financial_assistant.classification import work as classification_work
from personal_financial_assistant.rules import RulesCommitUnknown
from personal_financial_assistant.rules import storage as rule_storage
from personal_financial_assistant.transactions import (
    EnrichmentResult,
    EnrichmentUpdate,
    update_enrichment,
)


class Provider:
    def __init__(
        self,
        *,
        entered: asyncio.Event | None = None,
        release: asyncio.Event | None = None,
    ):
        self.entered = entered
        self.release = release
        self.calls = 0
        self.snapshots: list[EvidenceSnapshot] = []

    async def decide(self, evidence: EvidenceSnapshot) -> object:
        self.calls += 1
        self.snapshots.append(evidence)
        if self.entered is not None and self.release is not None:
            self.entered.set()
            await self.release.wait()
        return {
            "kind": "proposal",
            "category": "groceries",
            "transaction_type": "expense",
            "budget_treatment": "ordinary",
            "confidence": "90",
            "reasoning": "Synthetic",
            "uncertainty": "Synthetic",
            "evidence_refs": ["occurrence:1"],
            "contradictions": [],
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["busy", "lost"])
@pytest.mark.parametrize("response", ["valid", "invalid", "timeout"])
async def test_pinned_connection_failure_after_claim_is_unknown(
    migrated_url: str, failure: str, response: str
) -> None:
    engine = create_async_engine(migrated_url)
    connection = await engine.connect()
    try:
        async with engine.begin() as writer:
            await writer.execute(
                text(
                    "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')"
                )
            )
            await writer.execute(
                text(
                    "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, currency, booking_status, reconciliation_state) VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')"
                )
            )

        class BreakingProvider(Provider):
            async def decide(self, evidence: EvidenceSnapshot) -> object:
                if failure == "busy":
                    await connection.begin()
                else:
                    await connection.close()
                if response == "timeout":
                    raise TimeoutError("private")
                if response == "invalid":
                    return {"kind": "invalid"}
                return await super().decide(evidence)

        result = await classify_selected(connection, [1], uuid4(), BreakingProvider())
        assert result.items[0].status == "unknown"
        assert result.items[0].occurrence_id == 1
        assert result.items[0].work_id is not None
        assert result.items[0].attempt_id is not None
    finally:
        if not connection.closed:
            if connection.in_transaction():
                await connection.rollback()
            await connection.close()
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["busy", "lost"])
async def test_pinned_connection_failure_reports_each_selection_and_retry(
    migrated_url: str, failure: str
) -> None:
    engine = create_async_engine(migrated_url)
    connection = await engine.connect()
    try:
        if failure == "busy":
            await connection.begin()
        else:
            await connection.close()
        work_ids = [uuid4(), uuid4()]
        selected = await classify_selected(connection, [1, 2], uuid4(), Provider())
        assert [(item.occurrence_id, item.status) for item in selected.items] == [
            (1, "unknown"),
            (2, "unknown"),
        ]
        retried = await retry_classification_work(connection, work_ids, Provider())
        assert [
            (item.work_id, item.occurrence_id, item.status) for item in retried.items
        ] == [(work_ids[0], None, "unknown"), (work_ids[1], None, "unknown")]
    finally:
        if not connection.closed:
            if connection.in_transaction():
                await connection.rollback()
            await connection.close()
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("late_response", "read_unavailable"),
    [("valid", False), ("invalid", False), ("timeout", False), ("valid", True)],
)
async def test_expired_attempt_is_recovered_once_and_late_result_is_discarded(
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
    late_response: str,
    read_unavailable: bool,
) -> None:
    engine = create_async_engine(migrated_url)
    entered, release = asyncio.Event(), asyncio.Event()
    task: asyncio.Task[ClassificationSummary] | None = None
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')"
                )
            )
            await connection.execute(
                text(
                    "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, "
                    "currency, booking_status, reconciliation_state) "
                    "VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')"
                )
            )
        request = uuid4()

        class LateProvider(Provider):
            async def decide(self, evidence: EvidenceSnapshot) -> object:
                response = await super().decide(evidence)
                if late_response == "invalid":
                    return {"kind": "invalid"}
                if late_response == "timeout":
                    raise TimeoutError("private")
                return response

        original = LateProvider(entered=entered, release=release)
        task = asyncio.create_task(classify_selected(engine, [1], request, original))
        await asyncio.wait_for(entered.wait(), 5)
        records = await inspect_classification_work(engine, request_id=request)
        assert len(records) == 1
        assert records[0].state == "running"
        assert json.loads(original.snapshots[0].items["annotation:1"])["value"] is None
        await update_enrichment(
            engine, 1, EnrichmentUpdate(user_annotation="Changed synthetic context")
        )
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE ai_classification_attempt SET lease_expires_at = now() - interval '1 second'"
                )
            )
        replacement = Provider()
        recovered = await retry_classification_work(
            engine, [records[0].id], replacement
        )
        assert recovered.items[0].status == "confirmed"
        assert replacement.calls == 1
        with monkeypatch.context() as patch:
            if read_unavailable:

                def fail_read(*args: object) -> None:
                    raise SQLAlchemyError("private")

                patch.setattr(classification_work, "_item", fail_read)
            release.set()
            late = await asyncio.wait_for(task, 10)
        assert late.items[0].status == ("unknown" if read_unavailable else "failed")
        assert late.items[0].attempt_id == records[0].current_attempt_id
        if not read_unavailable:
            assert late.items[0].outcome is not None
            assert late.items[0].outcome.error_code == "lease_expired"
        checked = await inspect_classification_work(engine, request_id=request)
        assert checked[0].state == "completed"
        assert len(checked[0].attempt_ids) == 2
        assert [attempt.attempt_id for attempt in checked[0].attempts] == list(
            checked[0].attempt_ids
        )
        expired, completed = checked[0].attempts
        assert expired.status == "failed"
        assert expired.outcome is not None
        assert expired.outcome.error_code == "lease_expired"
        assert expired.outcome.evidence is None
        assert (
            json.loads(replacement.snapshots[0].items["annotation:1"])["value"]
            == "Changed synthetic context"
        )
        assert completed.status == "confirmed"
        assert completed.outcome is not None
        assert completed.outcome.decision is not None
        assert completed.outcome.decision.kind == "proposal"
        assert completed.outcome.decision.reasoning == "Synthetic"
        assert (
            checked[0].outcome is not None
            and checked[0].outcome.disposition == "confirmed"
        )
        replay = await retry_classification_work(engine, [records[0].id], replacement)
        assert replay.items[0].status == "confirmed"
        assert replacement.calls == 1
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM transaction_classification")
                )
                == 3
            )
            assert (
                await connection.scalar(
                    text(
                        "SELECT outcome->>'evidence' FROM ai_classification_attempt "
                        "WHERE disposition = 'failed'"
                    )
                )
                is None
            )
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE ai_classification_attempt SET outcome = jsonb_set("
                    "outcome, '{evidence}', "
                    "(SELECT outcome->'evidence' FROM ai_classification_attempt "
                    "WHERE disposition = 'confirmed')) WHERE disposition = 'failed'"
                )
            )
        legacy = await inspect_classification_work(engine, request_id=request)
        assert legacy[0].attempts[0].outcome is not None
        assert legacy[0].attempts[0].outcome.evidence is None
        with pytest.raises(IntegrityError):
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "INSERT INTO ai_classification_attempt "
                        "(id, work_id, occurrence_id, lease_token, lease_expires_at) "
                        "SELECT id, work_id, occurrence_id, lease_token, lease_expires_at "
                        "FROM ai_classification_attempt"
                    )
                )
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text(
                        "SELECT count(*) FROM ai_classification_attempt "
                        "WHERE disposition = 'failed' AND outcome->>'error_code' = 'lease_expired'"
                    )
                )
                == 1
            )
    finally:
        release.set()
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await engine.dispose()


@pytest.mark.asyncio
async def test_expired_response_before_recovery_remains_pending(
    migrated_url: str,
) -> None:
    engine = create_async_engine(migrated_url)
    entered, release = asyncio.Event(), asyncio.Event()
    task: asyncio.Task[ClassificationSummary] | None = None
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')"
                )
            )
            await connection.execute(
                text(
                    "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, "
                    "currency, booking_status, reconciliation_state) "
                    "VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')"
                )
            )
        request = uuid4()
        task = asyncio.create_task(
            classify_selected(
                engine, [1], request, Provider(entered=entered, release=release)
            )
        )
        await asyncio.wait_for(entered.wait(), 5)
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE ai_classification_attempt SET lease_expires_at = now() - interval '1 second'"
                )
            )
        release.set()
        late = await asyncio.wait_for(task, 10)
        assert late.items[0].status == "pending"
        records = await inspect_classification_work(engine, request_id=request)
        assert records[0].state == "running"
        assert records[0].attempts[0].status == "pending"
        retried = await retry_classification_work(engine, [records[0].id], Provider())
        assert retried.items[0].status == "confirmed"
    finally:
        release.set()
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await engine.dispose()


@pytest.mark.asyncio
async def test_completion_between_inspection_and_retry_does_not_start_new_attempt(
    migrated_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_async_engine(migrated_url)
    entered, release = asyncio.Event(), asyncio.Event()
    task: asyncio.Task[ClassificationSummary] | None = None
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')"
                )
            )
            await connection.execute(
                text(
                    "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, currency, booking_status, reconciliation_state) VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')"
                )
            )
        request = uuid4()
        original_provider = Provider(entered=entered, release=release)
        task = asyncio.create_task(
            classify_selected(engine, [1], request, original_provider)
        )
        await asyncio.wait_for(entered.wait(), 5)
        records = await inspect_classification_work(engine, request_id=request)
        original_claim: Callable[
            [classification_work.Database, UUID], Awaitable[object]
        ] = classification_work._claim_existing  # pyright: ignore[reportPrivateUsage]

        async def finish_before_claim(
            bind: classification_work.Database, work_id: UUID
        ) -> object:
            release.set()
            assert task is not None
            completed = await asyncio.wait_for(task, 10)
            assert completed.items[0].status == "confirmed"
            return await original_claim(bind, work_id)

        monkeypatch.setattr(classification_work, "_claim_existing", finish_before_claim)
        replacement = Provider()
        result = await retry_classification_work(engine, [records[0].id], replacement)
        assert result.items[0].status == "confirmed"
        assert replacement.calls == 0
        checked = await inspect_classification_work(engine, request_id=request)
        assert len(checked[0].attempts) == 1
        assert checked[0].attempts[0].status == "confirmed"
    finally:
        release.set()
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await engine.dispose()


@pytest.mark.asyncio
async def test_confirmed_rollback_records_failure_without_partial_writes(
    migrated_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_async_engine(migrated_url)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')"
                )
            )
            await connection.execute(
                text(
                    "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, "
                    "currency, booking_status, reconciliation_state) "
                    "VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')"
                )
            )
        original = service.apply_enrichment_in_session

        async def fail_after_flush(
            session: AsyncSession, occurrence_id: int, update: EnrichmentUpdate
        ) -> EnrichmentResult:
            await original(session, occurrence_id, update)
            raise SQLAlchemyError("private payload")

        with monkeypatch.context() as patch:
            patch.setattr(service, "apply_enrichment_in_session", fail_after_flush)
            result = await classify_selected(engine, [1], uuid4(), Provider())
        assert result.items[0].status == "failed"
        assert result.items[0].outcome is not None
        assert result.items[0].outcome.error_code == "storage_rollback"
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM transaction_classification")
                )
                == 0
            )
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM transaction_context")
                )
                == 0
            )
            assert (
                await connection.scalar(
                    text("SELECT state FROM ai_classification_work")
                )
                == "failed"
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_failed_rollback_is_reported_as_unknown(
    migrated_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_async_engine(migrated_url)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')"
                )
            )
            await connection.execute(
                text(
                    "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, "
                    "currency, booking_status, reconciliation_state) "
                    "VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')"
                )
            )
        request = uuid4()
        original = service.apply_enrichment_in_session

        async def fail_after_flush(
            session: AsyncSession, occurrence_id: int, update: EnrichmentUpdate
        ) -> EnrichmentResult:
            await original(session, occurrence_id, update)
            raise SQLAlchemyError("private payload")

        async def fail_rollback(session: AsyncSession) -> None:
            raise SQLAlchemyError("private payload")

        with monkeypatch.context() as patch:
            patch.setattr(service, "apply_enrichment_in_session", fail_after_flush)
            patch.setattr(AsyncSession, "rollback", fail_rollback)
            result = await classify_selected(engine, [1], request, Provider())
        assert result.items[0].status == "unknown"
        records = await inspect_classification_work(engine, request_id=request)
        assert records[0].state == "running"
        assert records[0].outcome is None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_lost_commit_ack_is_unknown_until_inspected(
    migrated_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_async_engine(migrated_url)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')"
                )
            )
            await connection.execute(
                text(
                    "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, "
                    "currency, booking_status, reconciliation_state) "
                    "VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')"
                )
            )
        request = uuid4()
        with monkeypatch.context() as patch:

            async def lost_ack(session: AsyncSession) -> None:
                await session.commit()
                raise RulesCommitUnknown("private payload")

            class LostAckProvider(Provider):
                async def decide(self, evidence: EvidenceSnapshot) -> object:
                    response = await super().decide(evidence)
                    patch.setattr(rule_storage, "commit_rules_transaction", lost_ack)
                    return response

            result = await classify_selected(engine, [1], request, LostAckProvider())
            assert result.items[0].status == "unknown"
        records = await inspect_classification_work(engine, request_id=request)
        assert records[0].state == "completed"
        assert records[0].outcome is not None
        assert records[0].outcome.disposition == "confirmed"
        retried = await retry_classification_work(engine, [records[0].id], Provider())
        assert retried.items[0].status == "confirmed"
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM ai_classification_attempt")
                )
                == 1
            )
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM transaction_classification")
                )
                == 3
            )
    finally:
        await engine.dispose()
