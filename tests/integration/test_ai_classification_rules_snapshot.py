import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from personal_financial_assistant.rules import (
    CategoryApplied,
    MerchantResolved,
    evaluate_rules,
    snapshot_rules,
)


@pytest.mark.asyncio
async def test_rules_snapshot_uses_current_rules_without_writing_conflicts(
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
                "INSERT INTO merchant (id, canonical_name) VALUES (1, 'Synthetic shop')",
                "INSERT INTO merchant_match (id, merchant_id, kind, original_text, normalized_text, origin, confirmed) VALUES (1, 1, 'alias', 'shop', 'shop', 'user', true)",
                "INSERT INTO merchant_default (id, merchant_id, category, origin, confirmed) VALUES (1, 1, 'food', 'user', true)",
                "INSERT INTO classification_preference (id, match_kind, match_text, category, origin) VALUES (1, 'substring_description', 'shop', 'other', 'ai')",
            ):
                await connection.execute(text(statement))
        snapshot = await snapshot_rules(engine, 1)
        assert isinstance(snapshot.merchant, MerchantResolved)
        assert snapshot.merchant.merchant_id == 1
        assert snapshot.merchant_name == "Synthetic shop"
        assert isinstance(snapshot.category, CategoryApplied)
        assert snapshot.category.value == "food"
        evidence = json.loads(snapshot.evidence)
        assert evidence["matching_rules"][0]["normalized_text"] == "shop"
        assert evidence["category_rules"][1]["match_text"] == "shop"
        assert len(snapshot.blocked_conflicts) == 1
        assert snapshot.blocked_conflicts[0].conflict_id is None
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM application_conflict")
                )
                == 0
            )
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM occurrence_evidence_revision")
                )
                == 0
            )
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM transaction_classification")
                )
                == 0
            )
        assert "Synthetic shop" not in repr(snapshot)
        await evaluate_rules(engine, 1)
        async with engine.begin() as connection:
            await connection.execute(
                text("UPDATE classification_preference SET revision = 2 WHERE id = 1")
            )
        stale = await snapshot_rules(engine, 1)
        assert stale.blocked_conflicts[0].state == "stale"
        assert stale.blocked_conflicts[0].conflict_id is not None
        async with engine.connect() as connection:
            assert await connection.scalar(
                text(
                    "SELECT state = 'pending' AND ai_revision = 1 FROM application_conflict"
                )
            )
    finally:
        await engine.dispose()


import json
