from decimal import Decimal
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

    async def decide(self, evidence: EvidenceSnapshot) -> dict[str, object]:
        self.calls += 1
        reference = next(key for key in evidence.items if key.startswith("occurrence:"))
        return {
            "kind": "proposal",
            "category": "groceries",
            "transaction_type": "expense",
            "budget_treatment": "ordinary",
            "confidence": "90.00",
            "reasoning": "Synthetic transaction",
            "uncertainty": "Synthetic limitation",
            "evidence_refs": [reference],
            "contradictions": [],
        }


@pytest.mark.asyncio
async def test_classifies_missing_dimensions_and_preserves_existing_values(
    migrated_url: str,
) -> None:
    engine = create_async_engine(migrated_url)
    try:
        async with engine.begin() as connection:
            for statement in (
                "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')",
                "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, currency, booking_status, reconciliation_state) VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')",
                "INSERT INTO transaction_classification (occurrence_id, dimension, value, status, source) VALUES (1, 'category', 'groceries', 'confirmed', 'user')",
            ):
                await connection.execute(text(statement))
        provider = Provider()
        request_id = uuid4()
        summary = await classify_selected(engine, [1], request_id, provider)
        assert summary.items[0].status == "confirmed"
        assert provider.calls == 1
        async with engine.connect() as connection:
            rows = (
                await connection.execute(
                    text(
                        "SELECT dimension, value, source, status, confidence "
                        "FROM transaction_classification ORDER BY dimension"
                    )
                )
            ).all()
            assert [(row.dimension, row.source, row.status) for row in rows] == [
                ("budget_treatment", "ai", "confirmed"),
                ("category", "user", "confirmed"),
                ("transaction_type", "ai", "confirmed"),
            ]
            assert all(
                str(row.confidence) == "90.00" for row in rows if row.source == "ai"
            )
            assert await connection.scalar(
                text("SELECT ai_explanation IS NOT NULL FROM transaction_context")
            )
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM ai_classification_attempt")
                )
                == 1
            )
        replay = await classify_selected(engine, [1], request_id, provider)
        assert replay.items[0].status == "confirmed"
        assert provider.calls == 1
        full = await classify_selected(engine, [1], uuid4(), provider)
        assert full.items[0].status == "not_eligible"
        assert provider.calls == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_one_hundred_classifications_persist_exact_confidence_metadata(
    migrated_url: str,
) -> None:
    engine = create_async_engine(migrated_url)

    class MixedProvider(Provider):
        async def decide(self, evidence: EvidenceSnapshot) -> dict[str, object]:
            response = await super().decide(evidence)
            response["confidence"] = "90.00" if self.calls % 2 else "70.25"
            return response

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
                    "FROM generate_series(1, 100) AS n"
                )
            )
            for statement in (
                "INSERT INTO source_file (sha256, transaction_row_count, account_id) VALUES (repeat('a',64), 100, 1)",
                "INSERT INTO transaction_observation (id, source_file_sha256, sheet_index, row_number, account_id, transaction_date, amount_minor, currency, operation, details, booking_status, category, candidate_key, occurrence_ordinal) SELECT n, repeat('a',64), 0, n, 1, '2025-01-01', -100, 'EUR', 'shop-' || n, 'details-' || n, 'booked', 'bank category', repeat('b',64), n FROM generate_series(1,100) n",
                "INSERT INTO occurrence_observation SELECT n, n FROM generate_series(1,100) n",
                "INSERT INTO transaction_classification (occurrence_id, dimension, value, status, source, confidence) SELECT n, CASE n % 4 WHEN 1 THEN 'category' WHEN 2 THEN 'transaction_type' ELSE 'budget_treatment' END, CASE n % 4 WHEN 1 THEN 'groceries' WHEN 2 THEN 'expense' ELSE 'ordinary' END, 'confirmed', 'user', 77.50 FROM generate_series(1,100) n WHERE n % 4 <> 0",
            ):
                await connection.execute(text(statement))
            before_observations = (
                await connection.execute(
                    text("SELECT * FROM transaction_observation ORDER BY id")
                )
            ).all()
            before_links = (
                await connection.execute(
                    text("SELECT * FROM occurrence_observation ORDER BY occurrence_id")
                )
            ).all()
            before_classifications = {
                (row.occurrence_id, row.dimension): tuple(row)
                for row in (
                    await connection.execute(
                        text(
                            "SELECT occurrence_id, dimension, value, status, source, confidence FROM transaction_classification"
                        )
                    )
                ).all()
            }
        provider = MixedProvider()
        result = await classify_selected(engine, list(range(1, 101)), uuid4(), provider)
        assert len(result.items) == 100
        assert [item.status for item in result.items] == [
            "confirmed",
            "provisional",
        ] * 50
        async with engine.connect() as connection:
            rows = (
                await connection.execute(
                    text(
                        "SELECT occurrence_id, dimension, value, status, source, confidence "
                        "FROM transaction_classification ORDER BY occurrence_id, dimension"
                    )
                )
            ).all()
            assert len(rows) == 300
            expected_values = {
                "category": "groceries",
                "transaction_type": "expense",
                "budget_treatment": "ordinary",
            }
            for row in rows:
                previous = before_classifications.get(
                    (row.occurrence_id, row.dimension)
                )
                if previous is not None:
                    assert tuple(row) == previous
                else:
                    assert row.value == expected_values[row.dimension]
                    assert row.source == "ai"
                    assert row.status == (
                        "confirmed" if row.occurrence_id % 2 else "provisional"
                    )
                    assert row.confidence == (
                        Decimal("90.00") if row.occurrence_id % 2 else Decimal("70.25")
                    )
            explanations = (
                await connection.execute(
                    text(
                        "SELECT occurrence_id, ai_explanation FROM transaction_context ORDER BY occurrence_id"
                    )
                )
            ).all()
            assert len(explanations) == 100
            for row in explanations:
                assert row.ai_explanation == (
                    "AI interpretation: Synthetic transaction\n"
                    "Uncertainty: Synthetic limitation\n"
                    f"Evidence: occurrence:{row.occurrence_id}"
                )
            assert (
                await connection.execute(
                    text("SELECT * FROM transaction_observation ORDER BY id")
                )
            ).all() == before_observations
            assert (
                await connection.execute(
                    text("SELECT * FROM occurrence_observation ORDER BY occurrence_id")
                )
            ).all() == before_links
    finally:
        await engine.dispose()
