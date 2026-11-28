import json

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from personal_financial_assistant.classification.evidence import (
    build_evidence_in_session,
)
from personal_financial_assistant.rules import rules_transaction


@pytest.mark.asyncio
async def test_evidence_keeps_sources_separate_limits_history_and_omits_notes(
    migrated_url: str,
) -> None:
    engine = create_async_engine(migrated_url)
    try:
        async with engine.begin() as connection:
            for statement in (
                "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')",
                "INSERT INTO source_file (sha256, transaction_row_count, account_id) VALUES (repeat('a',64), 26, 1)",
                "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, currency, booking_status, reconciliation_state) SELECT n, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed' FROM generate_series(1,25) n",
                "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, currency, booking_status, reconciliation_state) VALUES (1000, 1, '2025-02-01', -100, 'EUR', 'booked', 'confirmed')",
                "INSERT INTO transaction_observation (id, source_file_sha256, sheet_index, row_number, account_id, transaction_date, amount_minor, currency, operation, details, booking_status, category, candidate_key, occurrence_ordinal) SELECT n, repeat('a',64), 0, n, 1, '2025-01-01', -100, 'EUR', ' SHOP ', NULL, 'booked', 'source category', repeat('b',64), n FROM generate_series(1,25) n",
                "INSERT INTO transaction_observation (id, source_file_sha256, sheet_index, row_number, account_id, transaction_date, amount_minor, currency, operation, details, booking_status, category, candidate_key, occurrence_ordinal) VALUES (1000, repeat('a',64), 0, 26, 1, '2025-02-01', -100, 'EUR', 'shop', 'card payment', 'booked', NULL, repeat('c',64), 1)",
                "INSERT INTO occurrence_observation SELECT n, n FROM generate_series(1,25) n",
                "INSERT INTO occurrence_observation VALUES (1000, 1000)",
                "INSERT INTO transaction_context (occurrence_id, user_annotation) VALUES (1000, 'target note'), (25, 'historical private note')",
                "INSERT INTO transaction_classification (occurrence_id, dimension, value, status, source) VALUES (25, 'category', 'groceries', 'confirmed', 'user')",
            ):
                await connection.execute(text(statement))
        async with rules_transaction(engine) as session:
            snapshot = await build_evidence_in_session(session, 1000)
        history_ids = [
            int(key.split(":")[1])
            for key in snapshot.items
            if key.startswith("occurrence:") and key != "occurrence:1000"
        ]
        assert history_ids == list(range(25, 5, -1))
        assert (
            json.loads(snapshot.items["observation:1000:1000"])["operation"] == "shop"
        )
        assert (
            json.loads(snapshot.items["observation:25:25"])["bank_category"]
            == "source category"
        )
        assert json.loads(snapshot.items["annotation:1000"])["value"] == "target note"
        assert (
            json.loads(snapshot.items["classification:25:category"])["value"]
            == "groceries"
        )
        assert (
            json.loads(snapshot.items["classification:1000:category"])["value"] is None
        )
        assert "historical private note" not in repr(dict(snapshot.items))

        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE transaction_observation SET operation = 'different' WHERE id = 25"
                )
            )
        async with rules_transaction(engine) as session:
            changed = await build_evidence_in_session(session, 1000)
        assert "occurrence:25" not in changed.items
        assert "occurrence:5" in changed.items
        assert changed != snapshot
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_history_recomputes_merchant_matching_from_current_rules(
    migrated_url: str,
) -> None:
    engine = create_async_engine(migrated_url)
    try:
        async with engine.begin() as connection:
            for statement in (
                "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')",
                "INSERT INTO source_file (sha256, transaction_row_count, account_id) VALUES (repeat('a',64), 3, 1)",
                "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, currency, booking_status, reconciliation_state) SELECT n, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed' FROM generate_series(1,3) n",
                "INSERT INTO transaction_observation (id, source_file_sha256, sheet_index, row_number, account_id, transaction_date, amount_minor, currency, operation, booking_status, candidate_key, occurrence_ordinal) SELECT n, repeat('a',64), 0, n, 1, '2025-01-01', -100, 'EUR', CASE n WHEN 2 THEN 'chain' WHEN 3 THEN 'unrelated' ELSE 'shop' END, 'booked', repeat('b',64), n FROM generate_series(1,3) n",
                "INSERT INTO occurrence_observation SELECT n, n FROM generate_series(1,3) n",
                "INSERT INTO merchant (id, canonical_name) VALUES (1, 'Synthetic merchant')",
                "INSERT INTO merchant_match (id, merchant_id, kind, original_text, normalized_text, origin) VALUES (1, 1, 'alias', 'shop', 'shop', 'user'), (2, 1, 'alias', 'chain', 'chain', 'user')",
            ):
                await connection.execute(text(statement))
        async with rules_transaction(engine) as session:
            first = await build_evidence_in_session(session, 1)
        assert "occurrence:2" in first.items
        assert "occurrence:3" not in first.items
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE merchant_match SET enabled = false, revision = revision + 1 WHERE id = 2"
                )
            )
        async with rules_transaction(engine) as session:
            changed = await build_evidence_in_session(session, 1)
        assert "occurrence:2" not in changed.items
        assert changed != first
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_missing_evidence_is_explicit(migrated_url: str) -> None:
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
                    "currency, reconciliation_state) VALUES (1, 1, '2025-01-01', -100, 'EUR', 'unresolved')"
                )
            )
        async with rules_transaction(engine) as session:
            snapshot = await build_evidence_in_session(session, 1)
        assert json.loads(snapshot.items["observation-set:1"])["available"] is False
        assert json.loads(snapshot.items["annotation:1"])["value"] is None
        assert json.loads(snapshot.items["merchant:1"])["status"] == "no_match"
        assert json.loads(snapshot.items["occurrence:1"])["booking_status"] is None
    finally:
        await engine.dispose()
