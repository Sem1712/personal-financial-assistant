import asyncio

import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command


async def execute(url: str, statement: str) -> object:
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            result = await connection.execute(text(statement))
            return result.scalar() if result.returns_rows else None
    finally:
        await engine.dispose()


@pytest.mark.parametrize("existing", [False, True])
def test_upgrade_preserves_existing_schema(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    monkeypatch.setenv("PFA_DATABASE_URL", postgres_url)
    if existing:
        asyncio.run(execute(postgres_url, "CREATE TABLE existing_data (value integer)"))
        asyncio.run(execute(postgres_url, "INSERT INTO existing_data VALUES (42)"))
    command.upgrade(Config("alembic.ini"), "head")
    assert (
        asyncio.run(execute(postgres_url, "SELECT version_num FROM alembic_version"))
        == "0009_ai_classification"
    )
    if existing:
        assert (
            asyncio.run(execute(postgres_url, "SELECT value FROM existing_data")) == 42
        )


def test_upgrade_ignores_invalid_model_configuration(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PFA_DATABASE_URL", postgres_url)
    monkeypatch.setenv(
        "PFA_LMSTUDIO_URL", "http://remote.example:1234/v1/chat/completions"
    )
    command.upgrade(Config("alembic.ini"), "head")
    assert (
        asyncio.run(execute(postgres_url, "SELECT version_num FROM alembic_version"))
        == "0009_ai_classification"
    )


def test_upgrade_preserves_supported_schema_data(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PFA_DATABASE_URL", postgres_url)
    config = Config("alembic.ini")
    command.upgrade(config, "0001_ingestion_schema")
    statements = [
        (
            "INSERT INTO selected_account (id, account_reference, display_label) "
            "VALUES (1, 'synthetic', 'label')"
        ),
        (
            "INSERT INTO source_file (sha256, transaction_row_count, account_id) "
            "VALUES (repeat('a', 64), 2, 1)"
        ),
        (
            "INSERT INTO transaction_observation "
            "(id, source_file_sha256, sheet_index, row_number, account_id, transaction_date, "
            "amount_minor, currency, operation, details, booking_status, category, candidate_key, occurrence_ordinal) "
            "VALUES (1, repeat('a', 64), 0, 2, 1, '2022-01-01', -500, 'EUR', 'op', 'detail', 'booked', 'cat', repeat('b', 64), 1), "
            "(2, repeat('a', 64), 0, 3, 1, '2022-01-01', -500, 'EUR', 'op2', 'detail2', 'booked', 'cat2', repeat('b', 64), 2)"
        ),
        (
            "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, currency, booking_status, reconciliation_state) "
            "VALUES (1, 1, '2022-01-01', -500, 'EUR', 'booked', 'confirmed'), "
            "(2, 1, '2022-01-01', -500, 'EUR', 'pending', 'unresolved')"
        ),
        "INSERT INTO occurrence_observation VALUES (1, 1), (2, 2)",
    ]
    for statement in statements:
        asyncio.run(execute(postgres_url, statement))
    command.upgrade(config, "head")
    checks = [
        "SELECT count(*) = 1 FROM selected_account WHERE id = 1 AND account_reference = 'synthetic' AND display_label = 'label'",
        "SELECT count(*) = 1 FROM source_file WHERE sha256 = repeat('a', 64) AND transaction_row_count = 2 AND account_id = 1",
        "SELECT count(*) = 2 FROM transaction_observation WHERE account_id = 1 AND amount_minor = -500 AND currency = 'EUR' AND booking_status = 'booked' AND candidate_key = repeat('b', 64)",
        "SELECT count(*) = 1 FROM transaction_observation WHERE id = 2 AND row_number = 3 AND details = 'detail2' AND category = 'cat2' AND occurrence_ordinal = 2",
        "SELECT count(*) = 1 FROM transaction_occurrence WHERE id = 1 AND booking_status = 'booked' AND reconciliation_state = 'confirmed'",
        "SELECT count(*) = 1 FROM transaction_occurrence WHERE id = 2 AND booking_status IS NULL AND reconciliation_state = 'unresolved'",
        "SELECT count(*) = 1 FROM occurrence_observation WHERE occurrence_id = 1 AND observation_id = 1",
        "SELECT count(*) = 1 FROM occurrence_observation",
    ]
    for statement in checks:
        assert asyncio.run(execute(postgres_url, statement)) is True
    with pytest.raises(RuntimeError, match="unknown booking status"):
        command.downgrade(config, "0001_ingestion_schema")


def test_empty_source_constraint_and_downgrade(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PFA_DATABASE_URL", postgres_url)
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    asyncio.run(
        execute(
            postgres_url,
            "INSERT INTO source_file (sha256, transaction_row_count) VALUES (repeat('a', 64), 0)",
        )
    )
    with pytest.raises(IntegrityError):
        asyncio.run(
            execute(
                postgres_url,
                "INSERT INTO source_file (sha256, transaction_row_count) VALUES (repeat('b', 64), 1)",
            )
        )
    with pytest.raises(RuntimeError, match="empty sources have no account"):
        command.downgrade(config, "0002_unknown_status")


@pytest.mark.parametrize("existing", [False, True])
def test_ui_import_run_migration(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    monkeypatch.setenv("PFA_DATABASE_URL", postgres_url)
    config = Config("alembic.ini")
    if existing:
        command.upgrade(config, "0003_empty_source")
        asyncio.run(
            execute(
                postgres_url,
                "INSERT INTO selected_account (id, account_reference) "
                "VALUES (1, 'synthetic')",
            )
        )
        asyncio.run(
            execute(
                postgres_url,
                "INSERT INTO transaction_occurrence "
                "(id, account_id, transaction_date, amount_minor, currency, "
                "booking_status, reconciliation_state) "
                "VALUES (1, 1, '2022-01-01', -500, 'EUR', 'booked', 'confirmed')",
            )
        )

    command.upgrade(config, "head")
    assert (
        asyncio.run(execute(postgres_url, "SELECT version_num FROM alembic_version"))
        == "0009_ai_classification"
    )
    assert (
        asyncio.run(
            execute(
                postgres_url,
                "SELECT count(*) > 0 FROM pg_indexes "
                "WHERE tablename = 'ui_import_run' "
                "AND indexdef ILIKE '%started_at%'",
            )
        )
        is True
    )
    asyncio.run(
        execute(
            postgres_url,
            "INSERT INTO ui_import_run (id, state, started_at) "
            "VALUES ('00000000-0000-0000-0000-000000000001', 'running', now())",
        )
    )
    count_columns = (
        "files_seen",
        "files_processed",
        "files_unchanged",
        "rows_read",
        "transactions_added",
        "transactions_updated",
        "observations_unchanged",
        "unresolved_observations",
    )
    invalid_statements = (
        (
            "INSERT INTO ui_import_run (id, state, started_at) "
            "VALUES ('00000000-0000-0000-0000-000000000002', 'invalid', now())"
        ),
        "UPDATE ui_import_run SET state = 'failed', finished_at = now()",
    )
    for statement in invalid_statements:
        with pytest.raises(IntegrityError):
            asyncio.run(execute(postgres_url, statement))
    asyncio.run(
        execute(
            postgres_url,
            "UPDATE ui_import_run SET state = 'succeeded', finished_at = now(), "
            + ", ".join(f"{column} = 0" for column in count_columns),
        )
    )
    for column in count_columns:
        with pytest.raises(IntegrityError):
            asyncio.run(
                execute(postgres_url, f"UPDATE ui_import_run SET {column} = -1")
            )
    if existing:
        assert (
            asyncio.run(
                execute(
                    postgres_url,
                    "SELECT amount_minor FROM transaction_occurrence WHERE id = 1",
                )
            )
            == -500
        )
    command.downgrade(config, "0003_empty_source")
    assert (
        asyncio.run(
            execute(postgres_url, "SELECT to_regclass('ui_import_run') IS NULL")
        )
        is True
    )
    if existing:
        assert (
            asyncio.run(
                execute(
                    postgres_url,
                    "SELECT amount_minor FROM transaction_occurrence WHERE id = 1",
                )
            )
            == -500
        )


@pytest.mark.parametrize("existing", [False, True])
def test_transaction_enrichment_migration(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    monkeypatch.setenv("PFA_DATABASE_URL", postgres_url)
    config = Config("alembic.ini")
    if existing:
        command.upgrade(config, "0004_ui_import_run")
        for statement in (
            "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')",
            (
                "INSERT INTO transaction_occurrence "
                "(id, account_id, transaction_date, amount_minor, currency, booking_status, reconciliation_state) "
                "VALUES (1, 1, '2022-01-01', -500, 'EUR', 'booked', 'confirmed')"
            ),
            "INSERT INTO source_file (sha256, transaction_row_count, account_id) VALUES (repeat('a',64), 1, 1)",
            (
                "INSERT INTO transaction_observation "
                "(id, source_file_sha256, sheet_index, row_number, account_id, transaction_date, amount_minor, currency, booking_status, category, candidate_key, occurrence_ordinal) "
                "VALUES (1, repeat('a',64), 0, 1, 1, '2022-01-01', -500, 'EUR', 'booked', 'bank suggestion', repeat('b',64), 1)"
            ),
            "INSERT INTO occurrence_observation VALUES (1, 1)",
        ):
            asyncio.run(execute(postgres_url, statement))
    command.upgrade(config, "head")
    assert (
        asyncio.run(
            execute(postgres_url, "SELECT count(*) FROM transaction_classification")
        )
        == 0
    )
    assert (
        asyncio.run(execute(postgres_url, "SELECT count(*) FROM transaction_context"))
        == 0
    )
    if existing:
        assert (
            asyncio.run(
                execute(
                    postgres_url,
                    "SELECT category FROM transaction_observation WHERE id = 1",
                )
            )
            == "bank suggestion"
        )
        assert (
            asyncio.run(
                execute(postgres_url, "SELECT count(*) FROM occurrence_observation")
            )
            == 1
        )
        asyncio.run(
            execute(
                postgres_url,
                "INSERT INTO transaction_classification (occurrence_id, dimension, value, status, source) VALUES (1, 'category', 'groceries', 'confirmed', 'user')",
            )
        )
        with pytest.raises(IntegrityError):
            asyncio.run(
                execute(postgres_url, "DELETE FROM transaction_occurrence WHERE id = 1")
            )
        with pytest.raises(RuntimeError, match="enrichment"):
            command.downgrade(config, "0004_ui_import_run")
        asyncio.run(execute(postgres_url, "DELETE FROM transaction_classification"))
        asyncio.run(
            execute(
                postgres_url,
                "INSERT INTO transaction_context (occurrence_id, user_annotation) VALUES (1, 'note')",
            )
        )
        with pytest.raises(RuntimeError, match="enrichment"):
            command.downgrade(config, "0004_ui_import_run")
    else:
        command.downgrade(config, "0004_ui_import_run")


def test_category_whitespace_migration_preserves_existing_enrichment(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PFA_DATABASE_URL", postgres_url)
    config = Config("alembic.ini")
    command.upgrade(config, "0005_transaction_enrichment")
    statements = (
        "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')",
        "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, currency, booking_status, reconciliation_state) VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed'), (2, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')",
        "INSERT INTO transaction_classification (occurrence_id, dimension, value, status, source) VALUES (1, 'category', U&'\\FEFF', 'confirmed', 'user'), (2, 'category', U&'\\00A0', 'confirmed', 'user')",
    )
    for statement in statements:
        asyncio.run(execute(postgres_url, statement))
    with pytest.raises(RuntimeError, match="whitespace-only"):
        command.upgrade(config, "head")
    assert (
        asyncio.run(
            execute(postgres_url, "SELECT count(*) FROM transaction_classification")
        )
        == 2
    )
    assert (
        asyncio.run(execute(postgres_url, "SELECT version_num FROM alembic_version"))
        == "0005_transaction_enrichment"
    )
    asyncio.run(
        execute(
            postgres_url,
            "UPDATE transaction_classification SET value = 'food' WHERE occurrence_id = 2",
        )
    )
    command.upgrade(config, "head")
    assert (
        asyncio.run(
            execute(
                postgres_url,
                "SELECT value = U&'\\FEFF' FROM transaction_classification WHERE occurrence_id = 1",
            )
        )
        is True
    )
    assert (
        asyncio.run(
            execute(postgres_url, "SELECT count(*) FROM transaction_classification")
        )
        == 2
    )
    command.downgrade(config, "0005_transaction_enrichment")
    asyncio.run(
        execute(
            postgres_url,
            "UPDATE transaction_classification SET value = U&'\\00A0' WHERE occurrence_id = 2",
        )
    )


@pytest.mark.parametrize("existing", [False, True])
def test_merchant_rules_migration_preserves_prior_data(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    monkeypatch.setenv("PFA_DATABASE_URL", postgres_url)
    config = Config("alembic.ini")
    if existing:
        command.upgrade(config, "0006_category_whitespace")
        for statement in (
            "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')",
            (
                "INSERT INTO transaction_occurrence "
                "(id, account_id, transaction_date, amount_minor, currency, "
                "booking_status, reconciliation_state) "
                "VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')"
            ),
            (
                "INSERT INTO source_file (sha256, transaction_row_count, account_id) "
                "VALUES (repeat('a',64), 1, 1)"
            ),
            (
                "INSERT INTO transaction_observation "
                "(id, source_file_sha256, sheet_index, row_number, account_id, "
                "transaction_date, amount_minor, currency, operation, booking_status, "
                "candidate_key, occurrence_ordinal) VALUES "
                "(1, repeat('a',64), 0, 1, 1, '2025-01-01', -100, 'EUR', "
                "'synthetic merchant', 'booked', repeat('b',64), 1)"
            ),
            "INSERT INTO occurrence_observation VALUES (1, 1)",
            (
                "INSERT INTO transaction_classification "
                "(occurrence_id, dimension, value, status, source) "
                "VALUES (1, 'category', 'groceries', 'confirmed', 'user')"
            ),
            "INSERT INTO transaction_context (occurrence_id, user_annotation) VALUES (1, 'synthetic note')",
            (
                "INSERT INTO ui_import_run (id, state, started_at) "
                "VALUES ('00000000-0000-0000-0000-000000000001', 'running', now())"
            ),
        ):
            asyncio.run(execute(postgres_url, statement))

    command.upgrade(config, "head")
    assert (
        asyncio.run(execute(postgres_url, "SELECT version_num FROM alembic_version"))
        == "0009_ai_classification"
    )
    assert (
        asyncio.run(execute(postgres_url, "SELECT count(*) FROM rule_evaluation_work"))
        == 0
    )
    assert (
        asyncio.run(
            execute(postgres_url, "SELECT count(*) FROM occurrence_evidence_revision")
        )
        == 0
    )
    assert (
        asyncio.run(execute(postgres_url, "SELECT count(*) FROM rules_configuration"))
        == 1
    )
    if existing:
        for statement in (
            "SELECT count(*) = 1 FROM occurrence_observation WHERE occurrence_id = 1 AND observation_id = 1",
            "SELECT operation = 'synthetic merchant' FROM transaction_observation WHERE id = 1",
            "SELECT value = 'groceries' AND status = 'confirmed' AND source = 'user' FROM transaction_classification WHERE occurrence_id = 1",
            "SELECT user_annotation = 'synthetic note' FROM transaction_context WHERE occurrence_id = 1",
            "SELECT state = 'running' FROM ui_import_run WHERE id = '00000000-0000-0000-0000-000000000001'",
        ):
            assert asyncio.run(execute(postgres_url, statement)) is True
    command.downgrade(config, "0006_category_whitespace")


def test_merchant_rules_downgrade_refuses_to_delete_rules(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PFA_DATABASE_URL", postgres_url)
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    asyncio.run(
        execute(
            postgres_url,
            "INSERT INTO merchant (id, canonical_name, enabled, revision) "
            "VALUES (1, 'synthetic merchant', true, 1)",
        )
    )
    with pytest.raises(RuntimeError, match="rules"):
        command.downgrade(config, "0006_category_whitespace")
    assert asyncio.run(execute(postgres_url, "SELECT count(*) FROM merchant")) == 1


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO transaction_override (occurrence_id, category) VALUES (1, 'food')",
        "INSERT INTO occurrence_evidence_revision (occurrence_id) VALUES (1)",
        (
            "INSERT INTO rule_evaluation_work (occurrence_id, import_correlation_id, state) "
            "VALUES (1, '00000000-0000-0000-0000-000000000001', 'pending')"
        ),
    ],
)
def test_merchant_rules_downgrade_preserves_occurrence_data(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch, statement: str
) -> None:
    monkeypatch.setenv("PFA_DATABASE_URL", postgres_url)
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    for setup in (
        "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')",
        (
            "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, currency, "
            "booking_status, reconciliation_state) VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')"
        ),
        statement,
    ):
        asyncio.run(execute(postgres_url, setup))
    with pytest.raises(RuntimeError, match="rules"):
        command.downgrade(config, "0006_category_whitespace")
    assert (
        asyncio.run(execute(postgres_url, "SELECT version_num FROM alembic_version"))
        == "0009_ai_classification"
    )


def test_explanation_migration_preserves_legacy_outcomes_and_guards_downgrade(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PFA_DATABASE_URL", postgres_url)
    config = Config("alembic.ini")
    command.upgrade(config, "0007_merchant_rules")
    for statement in (
        "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')",
        "INSERT INTO transaction_occurrence (id, account_id, transaction_date, amount_minor, currency, booking_status, reconciliation_state) VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')",
        "INSERT INTO rule_evaluation_work (occurrence_id, import_correlation_id, state) VALUES (1, '00000000-0000-0000-0000-000000000001', 'completed')",
        "INSERT INTO rule_evaluation_outcome (occurrence_id, evidence_revision, merchant_status, matching_candidates, category_decision, winning_references, blocked_ai_conflicts) VALUES (1, 1, 'no_match', '[]', '{\"kind\":\"unchanged\",\"reason\":\"no_rule\"}', '[]', '[]')",
    ):
        asyncio.run(execute(postgres_url, statement))
    command.upgrade(config, "head")
    assert (
        asyncio.run(
            execute(
                postgres_url,
                "SELECT merchant_decision IS NULL AND category_conflict_candidates IS NULL "
                "AND category_decision->>'reason' = 'no_rule' FROM rule_evaluation_outcome",
            )
        )
        is True
    )
    asyncio.run(
        execute(
            postgres_url,
            'UPDATE rule_evaluation_outcome SET merchant_decision = \'{"status":"no_match"}\', '
            "category_conflict_candidates = '[]'",
        )
    )
    with pytest.raises(RuntimeError, match="explanations"):
        command.downgrade(config, "0007_merchant_rules")
    assert (
        asyncio.run(
            execute(
                postgres_url,
                "SELECT merchant_decision->>'status' FROM rule_evaluation_outcome",
            )
        )
        == "no_match"
    )


@pytest.mark.parametrize("existing", [False, True])
def test_ai_classification_migration(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    monkeypatch.setenv("PFA_DATABASE_URL", postgres_url)
    config = Config("alembic.ini")
    if existing:
        command.upgrade(config, "0008_outcome_explanations")
        for statement in (
            "INSERT INTO selected_account (id, account_reference) VALUES (1, 'synthetic')",
            (
                "INSERT INTO transaction_occurrence (id, account_id, transaction_date, "
                "amount_minor, currency, booking_status, reconciliation_state) "
                "VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')"
            ),
            (
                "INSERT INTO source_file (sha256, transaction_row_count, account_id) "
                "VALUES (repeat('a',64), 1, 1)"
            ),
            (
                "INSERT INTO transaction_observation "
                "(id, source_file_sha256, sheet_index, row_number, account_id, "
                "transaction_date, amount_minor, currency, operation, booking_status, "
                "candidate_key, occurrence_ordinal) VALUES "
                "(1, repeat('a',64), 0, 1, 1, '2025-01-01', -100, 'EUR', "
                "'synthetic merchant', 'booked', repeat('b',64), 1)"
            ),
            "INSERT INTO occurrence_observation VALUES (1, 1)",
            "INSERT INTO merchant (id, canonical_name) VALUES (1, 'synthetic merchant')",
            (
                "INSERT INTO classification_preference "
                "(id, match_kind, merchant_id, category, origin) "
                "VALUES (1, 'merchant', 1, 'groceries', 'user')"
            ),
            (
                "INSERT INTO transaction_classification (occurrence_id, dimension, "
                "value, status, source) VALUES (1, 'category', 'groceries', 'confirmed', 'user')"
            ),
            (
                "INSERT INTO rule_evaluation_work (occurrence_id, import_correlation_id, state) "
                "VALUES (1, '00000000-0000-0000-0000-000000000001', 'pending')"
            ),
        ):
            asyncio.run(execute(postgres_url, statement))

    command.upgrade(config, "head")
    assert asyncio.run(
        execute(
            postgres_url, "SELECT to_regclass('ai_classification_work') IS NOT NULL"
        )
    )
    assert asyncio.run(
        execute(
            postgres_url, "SELECT to_regclass('ai_classification_attempt') IS NOT NULL"
        )
    )
    if existing:
        assert asyncio.run(
            execute(
                postgres_url,
                "SELECT value = 'groceries' FROM transaction_classification WHERE occurrence_id = 1",
            )
        )
        assert asyncio.run(
            execute(postgres_url, "SELECT state = 'pending' FROM rule_evaluation_work")
        )
        assert asyncio.run(
            execute(
                postgres_url,
                "SELECT operation = 'synthetic merchant' FROM transaction_observation",
            )
        )
        assert asyncio.run(
            execute(
                postgres_url,
                "SELECT canonical_name = 'synthetic merchant' FROM merchant",
            )
        )
        assert asyncio.run(
            execute(
                postgres_url,
                "SELECT category = 'groceries' FROM classification_preference",
            )
        )
        asyncio.run(
            execute(
                postgres_url,
                "INSERT INTO ai_classification_work "
                "(id, occurrence_id, origin, import_correlation_id, state) VALUES "
                "('00000000-0000-0000-0000-000000000002', 1, 'new_import', "
                "'00000000-0000-0000-0000-000000000001', 'awaiting_rules')",
            )
        )
        with pytest.raises(IntegrityError):
            asyncio.run(
                execute(
                    postgres_url,
                    "INSERT INTO ai_classification_work "
                    "(id, occurrence_id, origin, import_correlation_id, state) VALUES "
                    "('00000000-0000-0000-0000-000000000003', 1, 'new_import', "
                    "'00000000-0000-0000-0000-000000000001', 'awaiting_rules')",
                )
            )
        with pytest.raises(IntegrityError):
            asyncio.run(
                execute(
                    postgres_url,
                    "INSERT INTO ai_classification_work "
                    "(id, occurrence_id, origin, request_id, state) VALUES "
                    "('00000000-0000-0000-0000-000000000004', 1, 'explicit', "
                    "'00000000-0000-0000-0000-000000000001', 'invalid')",
                )
            )
        asyncio.run(
            execute(
                postgres_url,
                "INSERT INTO ai_classification_work "
                "(id, occurrence_id, origin, request_id, state) VALUES "
                "('00000000-0000-0000-0000-000000000004', 1, 'explicit', "
                "'00000000-0000-0000-0000-000000000001', 'ready')",
            )
        )
        with pytest.raises(IntegrityError):
            asyncio.run(
                execute(
                    postgres_url,
                    "INSERT INTO ai_classification_work "
                    "(id, occurrence_id, origin, request_id, state) VALUES "
                    "('00000000-0000-0000-0000-000000000007', 1, 'explicit', "
                    "'00000000-0000-0000-0000-000000000001', 'ready')",
                )
            )
        with pytest.raises(IntegrityError):
            asyncio.run(
                execute(
                    postgres_url,
                    "INSERT INTO ai_classification_attempt "
                    "(id, work_id, occurrence_id, lease_token, lease_expires_at, confidence) VALUES "
                    "('00000000-0000-0000-0000-000000000005', "
                    "'00000000-0000-0000-0000-000000000002', 1, "
                    "'00000000-0000-0000-0000-000000000006', now(), 90.001)",
                )
            )
        with pytest.raises(IntegrityError):
            asyncio.run(
                execute(
                    postgres_url,
                    "INSERT INTO ai_classification_attempt "
                    "(id, work_id, occurrence_id, lease_token, lease_expires_at, "
                    "finished_at, disposition) VALUES "
                    "('00000000-0000-0000-0000-000000000005', "
                    "'00000000-0000-0000-0000-000000000002', 1, "
                    "'00000000-0000-0000-0000-000000000006', now(), now(), 'confirmed')",
                )
            )
        with pytest.raises(RuntimeError, match="classification"):
            command.downgrade(config, "0008_outcome_explanations")
    else:
        command.downgrade(config, "0008_outcome_explanations")
