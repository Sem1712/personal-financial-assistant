import asyncio
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from testcontainers.community.postgres import PostgresContainer

from alembic import command


@pytest.fixture(scope="session")
def postgres_server_url() -> Iterator[str]:
    with PostgresContainer("postgres:17", driver="asyncpg") as postgres:
        yield postgres.get_connection_url()


async def _database_command(server_url: str, statement: str) -> None:
    engine = create_async_engine(server_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.exec_driver_sql(statement)
    finally:
        await engine.dispose()


@contextmanager
def temporary_database(server_url: str, template: str | None = None) -> Generator[str]:
    name = f"pfa_test_{uuid4().hex}"
    template_clause = f' TEMPLATE "{template}"' if template else ""
    asyncio.run(
        _database_command(server_url, f'CREATE DATABASE "{name}"{template_clause}')
    )
    try:
        yield (
            make_url(server_url)
            .set(database=name)
            .render_as_string(hide_password=False)
        )
    finally:
        asyncio.run(
            _database_command(server_url, f'DROP DATABASE "{name}" WITH (FORCE)')
        )


@pytest.fixture(scope="session")
def migrated_template(postgres_server_url: str) -> Iterator[str]:
    with temporary_database(postgres_server_url) as url:
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setenv("PFA_DATABASE_URL", url)
            config_path = Path(__file__).resolve().parents[2] / "alembic.ini"
            command.upgrade(Config(str(config_path)), "head")
        name = make_url(url).database
        assert name is not None
        yield name


@pytest.fixture
def postgres_url(postgres_server_url: str) -> Iterator[str]:
    with temporary_database(postgres_server_url) as url:
        yield url


@pytest.fixture
def migrated_url(
    postgres_server_url: str, migrated_template: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[str]:
    with temporary_database(postgres_server_url, template=migrated_template) as url:
        monkeypatch.setenv("PFA_DATABASE_URL", url)
        yield url
