from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from personal_financial_assistant.classification import (
    EvidenceSnapshot,
    classify_selected,
)


class Provider:
    def __init__(self) -> None:
        self.calls = 0

    async def decide(self, evidence: EvidenceSnapshot) -> object:
        self.calls += 1
        return {
            "kind": "proposal",
            "category": "groceries",
            "transaction_type": "expense",
            "budget_treatment": "ordinary",
            "confidence": "99",
            "reasoning": "Synthetic evidence",
            "uncertainty": "Synthetic limitation",
            "evidence_refs": ["occurrence:1"],
            "contradictions": [],
        }


@pytest.mark.asyncio
async def test_existing_value_conflict_is_inspectable_and_never_overwrites(
    migrated_url: str,
) -> None:
    engine = create_async_engine(migrated_url)
    try:
        async with engine.begin() as connection:
            for statement in (
                "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')",
                "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, currency, booking_status, reconciliation_state) VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')",
                "INSERT INTO transaction_classification (occurrence_id, dimension, value, status, source) VALUES (1, 'category', 'transport', 'provisional', 'ai')",
                "INSERT INTO transaction_context (occurrence_id, ai_explanation) VALUES (1, 'original explanation')",
            ):
                await connection.execute(text(statement))
        provider = Provider()
        request = uuid4()
        result = await classify_selected(engine, [1], request, provider)
        assert result.items[0].status == "review_required"
        outcome = result.items[0].outcome
        assert outcome is not None
        assert outcome.conflicts[0].reason == "existing_value_conflict"
        assert outcome.conflicts[0].dimensions == ("category",)
        replay = await classify_selected(engine, [1], request, provider)
        assert replay.items[0].outcome == outcome
        assert provider.calls == 1
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM transaction_classification")
                )
                == 1
            )
            assert (
                await connection.scalar(
                    text(
                        "SELECT value FROM transaction_classification WHERE dimension = 'category'"
                    )
                )
                == "transport"
            )
            assert (
                await connection.scalar(
                    text("SELECT ai_explanation FROM transaction_context")
                )
                == "original explanation"
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_fully_classified_unresolved_rules_require_review_without_model(
    migrated_url: str,
) -> None:
    engine = create_async_engine(migrated_url)
    try:
        async with engine.begin() as connection:
            for statement in (
                "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')",
                "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, currency, booking_status, reconciliation_state) VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')",
                "INSERT INTO source_file (sha256, transaction_row_count, account_id) VALUES (repeat('a',64), 1, 1)",
                "INSERT INTO transaction_observation (id, source_file_sha256, sheet_index, row_number, account_id, transaction_date, amount_minor, currency, operation, booking_status, candidate_key, occurrence_ordinal) VALUES (1, repeat('a',64), 0, 1, 1, '2025-01-01', -100, 'EUR', 'shop', 'booked', repeat('b',64), 1)",
                "INSERT INTO occurrence_observation VALUES (1, 1)",
                "INSERT INTO classification_preference (id, match_kind, match_text, category, origin, confirmed) VALUES (1, 'exact_description', 'shop', 'food', 'user', true), (2, 'exact_description', 'shop', 'travel', 'user', true)",
                "INSERT INTO transaction_classification (occurrence_id, dimension, value, status, source) VALUES (1, 'category', 'food', 'confirmed', 'user'), (1, 'transaction_type', 'expense', 'confirmed', 'user'), (1, 'budget_treatment', 'ordinary', 'confirmed', 'user')",
            ):
                await connection.execute(text(statement))
        provider = Provider()
        request = uuid4()
        result = await classify_selected(engine, [1], request, provider)
        assert result.items[0].status == "review_required"
        assert provider.calls == 0
        assert result.items[0].outcome is not None
        assert result.items[0].outcome.conflicts[0].reason == "category_conflict"
        assert len(result.items[0].outcome.conflicts[0].rule_references) == 2
        replay = await classify_selected(engine, [1], request, provider)
        assert replay.items[0].outcome == result.items[0].outcome
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM transaction_classification")
                )
                == 3
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_twenty_protected_and_grounded_conflicts_never_write(
    migrated_url: str,
) -> None:
    engine = create_async_engine(migrated_url)

    class MixedProvider(Provider):
        async def decide(self, evidence: EvidenceSnapshot) -> object:
            reference = next(
                key for key in evidence.items if key.startswith("occurrence:")
            )
            occurrence_id = int(reference.split(":")[1])
            return {
                "kind": "proposal",
                "category": "groceries",
                "transaction_type": "expense",
                "budget_treatment": "ordinary",
                "confidence": "99",
                "reasoning": "Synthetic evidence",
                "uncertainty": "Synthetic limitation",
                "evidence_refs": [reference],
                "contradictions": (
                    [
                        {
                            "explanation": "Synthetic conflict",
                            "evidence_refs": [reference],
                        }
                    ]
                    if occurrence_id > 10
                    else []
                ),
            }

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
                    "SELECT n, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed' "
                    "FROM generate_series(1, 20) AS n"
                )
            )
            await connection.execute(
                text(
                    "INSERT INTO transaction_classification (occurrence_id, dimension, value, status, source) "
                    "SELECT n, 'category', 'transport', 'confirmed', 'user' FROM generate_series(1, 10) AS n"
                )
            )
        result = await classify_selected(
            engine, list(range(1, 21)), uuid4(), MixedProvider()
        )
        assert all(item.status == "review_required" for item in result.items)
        assert all(
            item.outcome is not None
            and item.occurrence_id is not None
            and item.outcome.conflicts[0].reason
            == (
                "existing_value_conflict"
                if item.occurrence_id <= 10
                else "provider_contradiction"
            )
            for item in result.items
        )
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM transaction_classification")
                )
                == 10
            )
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM transaction_context")
                )
                == 0
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_bank_category_is_nonbinding_but_unknown_references_are_rejected(
    migrated_url: str,
) -> None:
    engine = create_async_engine(migrated_url)

    class ReferencingProvider(Provider):
        async def decide(self, evidence: EvidenceSnapshot) -> object:
            reference = next(
                key for key in evidence.items if key.startswith("occurrence:")
            )
            return {
                "kind": "proposal",
                "category": "groceries",
                "transaction_type": "expense",
                "budget_treatment": "ordinary",
                "confidence": "99",
                "reasoning": "Synthetic evidence",
                "uncertainty": "Synthetic limitation",
                "evidence_refs": [
                    reference if reference == "occurrence:1" else "unknown"
                ],
                "contradictions": [],
            }

    try:
        async with engine.begin() as connection:
            for statement in (
                "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')",
                "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, currency, booking_status, reconciliation_state) VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed'), (2, 1, '2025-01-02', -100, 'EUR', 'booked', 'confirmed')",
                "INSERT INTO source_file (sha256, transaction_row_count, account_id) VALUES (repeat('a',64), 1, 1)",
                "INSERT INTO transaction_observation (id, source_file_sha256, sheet_index, row_number, account_id, transaction_date, amount_minor, currency, operation, category, booking_status, candidate_key, occurrence_ordinal) VALUES (1, repeat('a',64), 0, 1, 1, '2025-01-01', -100, 'EUR', 'shop', 'transport', 'booked', repeat('b',64), 1)",
                "INSERT INTO occurrence_observation VALUES (1, 1)",
            ):
                await connection.execute(text(statement))
        result = await classify_selected(engine, [1, 2], uuid4(), ReferencingProvider())
        assert [item.status for item in result.items] == ["confirmed", "rejected"]
        assert result.items[1].outcome is not None
        assert result.items[1].outcome.error_code == "unknown_evidence"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_override_and_confirmed_rule_conflicts_require_review(
    migrated_url: str,
) -> None:
    engine = create_async_engine(migrated_url)
    try:
        async with engine.begin() as connection:
            for statement in (
                "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')",
                "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, currency, booking_status, reconciliation_state) VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')",
                "INSERT INTO source_file (sha256, transaction_row_count, account_id) VALUES (repeat('a',64), 1, 1)",
                "INSERT INTO transaction_observation (id, source_file_sha256, sheet_index, row_number, account_id, transaction_date, amount_minor, currency, operation, booking_status, candidate_key, occurrence_ordinal) VALUES (1, repeat('a',64), 0, 1, 1, '2025-01-01', -100, 'EUR', 'shop', 'booked', repeat('b',64), 1)",
                "INSERT INTO occurrence_observation VALUES (1, 1)",
                "INSERT INTO transaction_override (occurrence_id, category) VALUES (1, 'travel')",
                "INSERT INTO classification_preference (id, match_kind, match_text, category, origin, confirmed) VALUES (1, 'exact_description', 'shop', 'food', 'user', true)",
            ):
                await connection.execute(text(statement))
        result = await classify_selected(engine, [1], uuid4(), Provider())
        assert result.items[0].status == "review_required"
        outcome = result.items[0].outcome
        assert outcome is not None
        assert {conflict.reason for conflict in outcome.conflicts} >= {
            "override_conflict",
            "protected_rule_conflict",
        }
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM transaction_classification")
                )
                == 0
            )
    finally:
        await engine.dispose()
