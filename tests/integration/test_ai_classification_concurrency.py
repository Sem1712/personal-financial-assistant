import asyncio
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from personal_financial_assistant.classification import (
    ClassificationSummary,
    EvidenceSnapshot,
    classify_selected,
)
from personal_financial_assistant.infrastructure.database import coordinate_writes
from personal_financial_assistant.ingestion.service import ingest_xlsx
from personal_financial_assistant.rules import (
    MerchantInput,
    PreferenceInput,
    PreferenceKind,
    create_merchant,
    create_preference,
    set_override,
)
from personal_financial_assistant.transactions import (
    EnrichmentUpdate,
    apply_enrichment_in_session,
    lock_occurrence,
    update_enrichment,
)
from tests.fixtures.intesa_xlsx import HEADINGS, workbook


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "writer", ["rule", "override", "enrichment", "in_session", "direct_lock", "import"]
)
async def test_existing_writers_wait_for_classification_coordination(
    migrated_url: str, writer: str, tmp_path: Path
) -> None:
    engine = create_async_engine(migrated_url)
    task: asyncio.Task[None] | None = None
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO selected_account (id, account_reference) VALUES (1, 'TEST')"
                )
            )
            await connection.execute(
                text(
                    "INSERT INTO transaction_occurrence "
                    "(id, account_id, transaction_date, amount_minor, currency, "
                    "booking_status, reconciliation_state) "
                    "VALUES (100, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')"
                )
            )

        async def run_writer() -> None:
            if writer == "rule":
                await create_merchant(engine, MerchantInput("synthetic"))
            elif writer == "override":
                await set_override(engine, 100, "groceries")
            elif writer == "enrichment":
                await update_enrichment(
                    engine, 100, EnrichmentUpdate(user_annotation="synthetic")
                )
            elif writer == "in_session":
                async with AsyncSession(engine) as session, session.begin():
                    await apply_enrichment_in_session(
                        session, 100, EnrichmentUpdate(user_annotation="synthetic")
                    )
            elif writer == "direct_lock":
                async with AsyncSession(engine) as session, session.begin():
                    await lock_occurrence(session, 100)
            else:
                await ingest_xlsx(tmp_path, engine)

        if writer == "import":
            row = ["01/01/2022", "shop", "", "TEST", "CONTABILIZZATO", "", "EUR", -5]
            (tmp_path / "synthetic.xlsx").write_bytes(workbook([HEADINGS, row]))
        async with engine.connect() as holder:
            await holder.execute(text("SELECT pg_advisory_xact_lock(7718259)"))
            task = asyncio.create_task(run_writer())
            try:
                async with engine.connect() as observer, asyncio.timeout(5):
                    while not await observer.scalar(
                        text(
                            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
                            "AND classid = 0 AND objid = 7718259 AND NOT granted)"
                        )
                    ):
                        if task.done():
                            await task
                            pytest.fail("Writer did not acquire the coordination lock")
                        await asyncio.sleep(0.02)
                    if writer == "import":
                        assert not await observer.scalar(
                            text("SELECT pg_try_advisory_xact_lock(7718257)")
                        )
            finally:
                await holder.rollback()
        await asyncio.wait_for(task, timeout=5)
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await engine.dispose()


@pytest.mark.asyncio
async def test_coordination_preserves_a_shorter_caller_timeout(
    migrated_url: str,
) -> None:
    engine = create_async_engine(migrated_url)
    try:
        async with AsyncSession(engine) as session, session.begin():
            await session.execute(text("SET LOCAL lock_timeout = '100ms'"))
            await coordinate_writes(session)
            assert await session.scalar(text("SHOW lock_timeout")) == "100ms"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_ui_ownership_does_not_block_unrelated_writers(migrated_url: str) -> None:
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
        async with engine.connect() as owner:
            await owner.execute(text("SELECT pg_advisory_lock(7718258)"))
            try:
                await asyncio.wait_for(
                    update_enrichment(
                        engine, 1, EnrichmentUpdate(user_annotation="synthetic")
                    ),
                    2,
                )
            finally:
                await owner.execute(text("SELECT pg_advisory_unlock(7718258)"))
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["target", "history", "rules", "new_history"])
async def test_inflight_decision_does_not_commit_stale_evidence(
    migrated_url: str, tmp_path: Path, change: str
) -> None:
    engine = create_async_engine(migrated_url)
    entered = asyncio.Event()
    release = asyncio.Event()

    class PausedProvider:
        async def decide(self, evidence: EvidenceSnapshot) -> object:
            entered.set()
            await release.wait()
            return {
                "kind": "proposal",
                "category": "groceries",
                "transaction_type": "expense",
                "budget_treatment": "ordinary",
                "confidence": "99",
                "reasoning": "Synthetic",
                "uncertainty": "Synthetic",
                "evidence_refs": ["occurrence:1000"],
                "contradictions": [],
            }

    task: asyncio.Task[ClassificationSummary] | None = None
    try:
        async with engine.begin() as connection:
            for statement in (
                "INSERT INTO selected_account (id, account_reference) VALUES (1, 'TEST')",
                "INSERT INTO source_file (sha256, transaction_row_count, account_id) VALUES (repeat('a',64), 2, 1)",
                "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, currency, booking_status, reconciliation_state) VALUES (1000, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed'), (1001, 1, '2025-01-02', -100, 'EUR', 'booked', 'confirmed')",
                "INSERT INTO transaction_observation (id, source_file_sha256, sheet_index, row_number, account_id, transaction_date, amount_minor, currency, operation, booking_status, candidate_key, occurrence_ordinal) VALUES (1000, repeat('a',64), 0, 1, 1, '2025-01-01', -100, 'EUR', 'shop', 'booked', repeat('b',64), 1), (1001, repeat('a',64), 0, 2, 1, '2025-01-02', -100, 'EUR', 'shop', 'booked', repeat('c',64), 1)",
                "INSERT INTO occurrence_observation VALUES (1000, 1000), (1001, 1001)",
            ):
                await connection.execute(text(statement))
        task = asyncio.create_task(
            classify_selected(engine, [1000], uuid4(), PausedProvider())
        )
        await asyncio.wait_for(entered.wait(), 5)
        if change == "target":
            await update_enrichment(
                engine, 1000, EnrichmentUpdate(user_annotation="new note")
            )
        elif change == "history":
            await update_enrichment(
                engine,
                1001,
                EnrichmentUpdate.model_validate(
                    {
                        "category": {
                            "value": "food",
                            "status": "confirmed",
                            "source": "user",
                        }
                    }
                ),
            )
        elif change == "rules":
            await create_preference(
                engine,
                PreferenceInput(
                    PreferenceKind.EXACT_DESCRIPTION, "food", match_text="shop"
                ),
            )
        else:
            row = ["03/01/2025", "shop", "", "TEST", "CONTABILIZZATO", "", "EUR", -1]
            (tmp_path / "new.xlsx").write_bytes(workbook([HEADINGS, row]))
            await ingest_xlsx(tmp_path, engine)
        release.set()
        result = await asyncio.wait_for(task, 10)
        assert result.items[0].status == "review_required"
        assert result.items[0].outcome is not None
        assert result.items[0].outcome.reason == "evidence_changed"
        assert result.items[0].outcome.current_evidence is not None
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text(
                        "SELECT count(*) FROM transaction_classification WHERE occurrence_id = 1000"
                    )
                )
                == 0
            )
    finally:
        release.set()
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await engine.dispose()
