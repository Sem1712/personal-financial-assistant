import asyncio
import os

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.conftest import temporary_database


async def execute(url: str, statement: str) -> object:
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            result = await connection.execute(text(statement))
            return result.scalar() if result.returns_rows else None
    finally:
        await engine.dispose()


def test_empty_database_fixture_has_no_application_schema(postgres_url: str) -> None:
    assert (
        asyncio.run(execute(postgres_url, "SELECT to_regclass('alembic_version')"))
        is None
    )
    assert (
        asyncio.run(execute(postgres_url, "SELECT to_regclass('selected_account')"))
        is None
    )


def test_migrated_database_fixture_preserves_configuration(migrated_url: str) -> None:
    assert os.environ["PFA_DATABASE_URL"] == migrated_url
    assert (
        asyncio.run(execute(migrated_url, "SELECT count(*) FROM rules_configuration"))
        == 1
    )


def test_migrated_databases_isolate_commits_schema_and_sequences(
    postgres_server_url: str, migrated_template: str
) -> None:
    with temporary_database(postgres_server_url, migrated_template) as first:
        assert (
            asyncio.run(
                execute(
                    first,
                    "INSERT INTO selected_account (account_reference) VALUES ('first') RETURNING id",
                )
            )
            == 1
        )
        asyncio.run(execute(first, "DELETE FROM rules_configuration"))
        asyncio.run(execute(first, "CREATE TABLE test_only (id integer)"))

        with temporary_database(postgres_server_url, migrated_template) as second:
            assert (
                asyncio.run(execute(second, "SELECT count(*) FROM selected_account"))
                == 0
            )
            assert (
                asyncio.run(execute(second, "SELECT count(*) FROM rules_configuration"))
                == 1
            )
            assert (
                asyncio.run(execute(second, "SELECT to_regclass('test_only')")) is None
            )
            assert (
                asyncio.run(
                    execute(
                        second,
                        "INSERT INTO selected_account (account_reference) VALUES ('second') RETURNING id",
                    )
                )
                == 1
            )


def test_database_is_dropped_when_test_fails(postgres_server_url: str) -> None:
    name = ""
    with (
        pytest.raises(RuntimeError, match="intentional failure"),
        temporary_database(postgres_server_url) as url,
    ):
        name = make_url(url).database or ""
        raise RuntimeError("intentional failure")
    assert name
    assert (
        asyncio.run(
            execute(
                postgres_server_url,
                f"SELECT count(*) FROM pg_database WHERE datname = '{name}'",
            )
        )
        == 0
    )
