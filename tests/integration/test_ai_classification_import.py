import asyncio
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from personal_financial_assistant.classification import (
    EvidenceSnapshot,
    inspect_classification_work,
    retry_classification_work,
)
from personal_financial_assistant.classification.lmstudio import local_decision_provider
from personal_financial_assistant.infrastructure.settings import load_database_settings
from personal_financial_assistant.ingestion.service import ingest_xlsx
from personal_financial_assistant.rules import (
    PreferenceInput,
    PreferenceKind,
    RulesStorageError,
    create_preference,
)
from personal_financial_assistant.rules import work as rule_work
from tests.fixtures.intesa_xlsx import HEADINGS, workbook


class Provider:
    def __init__(self) -> None:
        self.calls = 0

    async def decide(self, evidence: EvidenceSnapshot) -> object:
        self.calls += 1
        reference = next(key for key in evidence.items if key.startswith("occurrence:"))
        return {
            "kind": "proposal",
            "category": "food",
            "transaction_type": "expense",
            "budget_treatment": "ordinary",
            "confidence": "90",
            "reasoning": "Synthetic",
            "uncertainty": "Synthetic",
            "evidence_refs": [reference],
            "contradictions": [],
        }


@pytest.mark.asyncio
async def test_import_classifies_after_rules_once_across_reconciliation(
    tmp_path: Path, migrated_url: str
) -> None:
    pending = ["01/01/2022", "shop", "", "TEST", "NON CONTABILIZZATO", "", "EUR", -5]
    booked = ["01/01/2022", "shop", "", "TEST", "CONTABILIZZATO", "", "EUR", -5]
    (tmp_path / "pending.xlsx").write_bytes(workbook([HEADINGS, pending]))
    engine = create_async_engine(migrated_url)
    provider = Provider()
    try:
        await create_preference(
            engine,
            PreferenceInput(
                PreferenceKind.EXACT_DESCRIPTION, "food", match_text="shop"
            ),
        )
        result = await ingest_xlsx(tmp_path, engine, provider=provider)
        assert result.evaluation.completed == 1
        assert result.classification.items[0].status == "confirmed"
        assert provider.calls == 1
        async with engine.connect() as connection:
            category = (
                await connection.execute(
                    text(
                        "SELECT value, source FROM transaction_classification WHERE dimension = 'category'"
                    )
                )
            ).one()
            assert tuple(category) == ("food", "rule")
        repeat = await ingest_xlsx(tmp_path, engine, provider=provider)
        assert not repeat.classification.items
        (tmp_path / "booked.xlsx").write_bytes(workbook([HEADINGS, booked]))
        reconciled = await ingest_xlsx(tmp_path, engine, provider=provider)
        assert reconciled.transactions_added == 0
        assert not reconciled.classification.items
        assert provider.calls == 1
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM ai_classification_work")
                )
                == 1
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_unconfigured_provider_preserves_import_and_allows_explicit_retry(
    tmp_path: Path, migrated_url: str
) -> None:
    row = ["01/01/2022", "shop", "", "TEST", "CONTABILIZZATO", "", "EUR", -5]
    (tmp_path / "input.xlsx").write_bytes(workbook([HEADINGS, row]))
    engine = create_async_engine(migrated_url)
    try:
        result = await ingest_xlsx(tmp_path, engine)
        assert result.transactions_added == 1
        assert result.classification.items[0].status == "failed"
        records = await inspect_classification_work(
            engine, import_correlation_id=result.correlation_id
        )
        assert records[0].state == "failed"
        retried = await retry_classification_work(engine, [records[0].id], Provider())
        assert retried.items[0].status == "confirmed"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        (
            "PFA_LMSTUDIO_URL",
            "http://remote.example:1234/v1/chat/completions",
            "provider_invalid_lmstudio_url",
        ),
        ("PFA_LMSTUDIO_MODEL", " ", "provider_invalid_lmstudio_model"),
    ],
)
async def test_invalid_model_configuration_preserves_import(
    tmp_path: Path,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: str,
    code: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PFA_DATABASE_URL", migrated_url)
    monkeypatch.setenv("PFA_LMSTUDIO_MODEL", "synthetic")
    monkeypatch.setenv(field, value)
    rows = [
        ["01/01/2022", "shop", "", "TEST", "CONTABILIZZATO", "", "EUR", -5],
        ["02/01/2022", "shop", "", "TEST", "CONTABILIZZATO", "", "EUR", -6],
    ]
    (tmp_path / "input.xlsx").write_bytes(workbook([HEADINGS, *rows]))
    engine = create_async_engine(migrated_url)
    try:
        settings = await load_database_settings()
        async with local_decision_provider(settings) as provider:
            result = await ingest_xlsx(tmp_path, engine, provider=provider)
        assert result.transactions_added == 2
        assert [item.status for item in result.classification.items] == [
            "failed",
            "failed",
        ]
        assert all(
            item.outcome and item.outcome.error_code == code
            for item in result.classification.items
        )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_retry_finishes_rules_before_automatic_classification(
    tmp_path: Path, migrated_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = ["01/01/2022", "shop", "", "TEST", "CONTABILIZZATO", "", "EUR", -5]
    (tmp_path / "input.xlsx").write_bytes(workbook([HEADINGS, row]))
    engine = create_async_engine(migrated_url)
    provider = Provider()
    try:

        async def fail(*args: object) -> None:
            raise RulesStorageError("private")

        with monkeypatch.context() as patch:
            patch.setattr(rule_work, "apply_evaluation_in_session", fail)
            result = await ingest_xlsx(tmp_path, engine, provider=provider)
        assert result.transactions_added == 1
        assert result.evaluation.failed == 1
        assert result.classification.items[0].status == "pending"
        assert provider.calls == 0
        records = await inspect_classification_work(
            engine, import_correlation_id=result.correlation_id
        )
        assert records[0].state == "awaiting_rules"
        retried = await retry_classification_work(engine, [records[0].id], provider)
        assert retried.items[0].status == "confirmed"
        assert provider.calls == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_cancelled_post_commit_import_keeps_recoverable_work(
    tmp_path: Path, migrated_url: str
) -> None:
    row = ["01/01/2022", "shop", "", "TEST", "CONTABILIZZATO", "", "EUR", -5]
    (tmp_path / "input.xlsx").write_bytes(workbook([HEADINGS, row]))
    engine = create_async_engine(migrated_url)
    entered = asyncio.Event()

    class WaitingProvider(Provider):
        async def decide(self, evidence: EvidenceSnapshot) -> object:
            entered.set()
            await asyncio.Event().wait()
            return await super().decide(evidence)

    task = asyncio.create_task(
        ingest_xlsx(tmp_path, engine, provider=WaitingProvider())
    )
    try:
        await asyncio.wait_for(entered.wait(), 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        records = await inspect_classification_work(engine, occurrence_ids=[1])
        assert records[0].state == "running"
        async with engine.begin() as connection:
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM transaction_occurrence")
                )
                == 1
            )
            await connection.execute(
                text(
                    "UPDATE ai_classification_attempt SET lease_expires_at = now() - interval '1 second'"
                )
            )
        retry = await retry_classification_work(engine, [records[0].id], Provider())
        assert retry.items[0].status == "confirmed"
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await engine.dispose()


@pytest.mark.asyncio
async def test_import_reports_each_provider_failure_without_losing_transactions(
    tmp_path: Path, migrated_url: str
) -> None:
    rows = [
        ["01/01/2022", "shop", "", "TEST", "CONTABILIZZATO", "", "EUR", -5],
        ["02/01/2022", "shop", "", "TEST", "CONTABILIZZATO", "", "EUR", -6],
    ]
    (tmp_path / "input.xlsx").write_bytes(workbook([HEADINGS, *rows]))
    engine = create_async_engine(migrated_url)

    class FailingProvider:
        def __init__(self) -> None:
            self.calls = 0

        async def decide(self, evidence: EvidenceSnapshot) -> object:
            self.calls += 1
            if self.calls == 1:
                raise TimeoutError("private payload")
            return {"kind": "proposal", "category": "private"}

    try:
        result = await ingest_xlsx(tmp_path, engine, provider=FailingProvider())
        assert result.transactions_added == 2
        assert [item.status for item in result.classification.items] == [
            "failed",
            "rejected",
        ]
        codes = [
            item.outcome.error_code
            for item in result.classification.items
            if item.outcome
        ]
        assert codes == ["provider_timeout", "invalid_shape"]
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM transaction_occurrence")
                )
                == 2
            )
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM transaction_classification")
                )
                == 0
            )
    finally:
        await engine.dispose()
