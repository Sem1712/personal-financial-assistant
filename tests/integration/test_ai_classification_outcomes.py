from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from personal_financial_assistant.classification import (
    EvidenceSnapshot,
    classify_selected,
)


class Provider:
    def __init__(self, response: dict[str, object]) -> None:
        self.response = response
        self.calls = 0

    async def decide(self, evidence: EvidenceSnapshot) -> object:
        self.calls += 1
        return self.response


def proposal(confidence: str) -> dict[str, object]:
    return {
        "kind": "proposal",
        "category": "groceries",
        "transaction_type": "expense",
        "budget_treatment": "ordinary",
        "confidence": confidence,
        "reasoning": "Synthetic evidence",
        "uncertainty": "Synthetic limitation",
        "evidence_refs": ["occurrence:1"],
        "contradictions": [],
        "clarification_needed": "What was purchased?",
    }


async def setup(engine: AsyncEngine) -> None:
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("confidence", "disposition", "row_count"),
    [
        ("0", "clarification_required", 0),
        ("69.99", "clarification_required", 0),
        ("70", "provisional", 3),
        ("89.99", "provisional", 3),
        ("90", "confirmed", 3),
        ("100", "confirmed", 3),
    ],
)
async def test_confidence_outcomes_are_persisted_atomically(
    migrated_url: str, confidence: str, disposition: str, row_count: int
) -> None:
    engine = create_async_engine(migrated_url)
    try:
        await setup(engine)
        provider = Provider(proposal(confidence))
        request = uuid4()
        result = await classify_selected(engine, [1], request, provider)
        assert result.items[0].status == disposition
        assert result.items[0].outcome is not None
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM transaction_classification")
                )
                == row_count
            )
            assert await connection.scalar(
                text("SELECT count(*) FROM transaction_context")
            ) == int(row_count > 0)
            assert (
                await connection.scalar(
                    text("SELECT disposition FROM ai_classification_attempt")
                )
                == disposition
            )
        replay = await classify_selected(engine, [1], request, provider)
        assert replay.items[0].status == disposition
        assert provider.calls == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_clarification_only_never_creates_classification(
    migrated_url: str,
) -> None:
    engine = create_async_engine(migrated_url)
    try:
        await setup(engine)
        provider = Provider(
            {
                "kind": "clarification_only",
                "reason": "Not enough data",
                "clarification_needed": "What was purchased?",
            }
        )
        result = await classify_selected(engine, [1], uuid4(), provider)
        assert result.items[0].status == "clarification_required"
        assert result.items[0].outcome is not None
        assert result.items[0].outcome.decision is not None
        assert result.items[0].outcome.decision.kind == "clarification_only"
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
    finally:
        await engine.dispose()
