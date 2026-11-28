import asyncio
from unittest.mock import patch

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from personal_financial_assistant.infrastructure.model_client import (
    LocalModelClient,
    ModelTransportError,
)
from personal_financial_assistant.infrastructure.settings import Settings


def settings(url: str = "http://127.0.0.1:1234/v1/chat/completions") -> Settings:
    return Settings(
        database_url=SecretStr("postgresql+asyncpg://user:password@localhost/db"),
        lmstudio_url=url,
        lmstudio_model="synthetic",
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:1234/v1/chat/completions",
        "http://192.0.2.1:1234/v1/chat/completions",
        "https://127.0.0.1:1234/v1/chat/completions",
        "http://user:password@127.0.0.1:1234/v1/chat/completions",
        "http://127.0.0.1:1234/v1/chat/completions?x=1",
        "http://127.0.0.1:1234/v1/chat/completions#x",
        "http://127.0.0.1:1234/other",
        "http://127.0.0.1:0/v1/chat/completions",
    ],
)
def test_model_url_requires_literal_loopback_and_expected_path(url: str) -> None:
    with pytest.raises(ValidationError):
        settings(url)


def test_invalid_url_validation_does_not_expose_credentials() -> None:
    with pytest.raises(ValidationError) as error:
        settings("http://user:secret@127.0.0.1:1234/v1/chat/completions")
    assert "secret" not in str(error.value)
    assert "secret" not in repr(error.value.errors())


def test_model_url_accepts_ipv6_loopback() -> None:
    assert settings("http://[::1]:1234/v1/chat/completions").lmstudio_url.startswith(
        "http://[::1]"
    )


@pytest.mark.asyncio
async def test_client_disables_environment_proxy_and_configures_timeouts() -> None:
    original = httpx.AsyncClient
    with patch(
        "personal_financial_assistant.infrastructure.model_client.httpx.AsyncClient",
        wraps=original,
    ) as factory:
        async with LocalModelClient(
            settings(), transport=httpx.MockTransport(lambda _: httpx.Response(200))
        ):
            pass
        kwargs = factory.call_args.kwargs
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        timeout = kwargs["timeout"]
        assert isinstance(timeout, httpx.Timeout)
        assert all(
            value is not None and value > 0
            for value in (timeout.connect, timeout.read, timeout.write, timeout.pool)
        )


@pytest.mark.asyncio
async def test_redirect_is_not_followed_and_errors_are_sanitized() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(302, headers={"Location": "http://192.0.2.1/secret"})

    async with LocalModelClient(
        settings(), transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(ModelTransportError) as error:
            await client.post({"private": "sensitive description"})
    assert len(calls) == 1
    assert "sensitive" not in str(error.value)
    assert "192.0.2.1" not in str(error.value)


@pytest.mark.asyncio
async def test_large_response_is_rejected() -> None:
    async with LocalModelClient(
        settings(),
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=b"a" * 1_048_577)
        ),
    ) as client:
        with pytest.raises(ModelTransportError, match="too large"):
            await client.post({})


@pytest.mark.asyncio
async def test_provider_timeout_and_cancellation() -> None:
    entered = asyncio.Event()

    async def handler(_: httpx.Request) -> httpx.Response:
        entered.set()
        await asyncio.Event().wait()
        return httpx.Response(200)

    async with LocalModelClient(
        settings(), transport=httpx.MockTransport(handler), overall_timeout=0.1
    ) as client:
        with pytest.raises(ModelTransportError, match="timeout"):
            await client.post({"private": "synthetic"})

    entered.clear()
    async with LocalModelClient(
        settings(), transport=httpx.MockTransport(handler)
    ) as client:
        task = asyncio.create_task(client.post({}))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_calls_are_bounded_and_client_is_closed() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    active = 0
    maximum = 0

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        entered.set()
        await release.wait()
        active -= 1
        return httpx.Response(200, json={"ok": True})

    async with LocalModelClient(
        settings(), transport=httpx.MockTransport(handler)
    ) as client:
        first = asyncio.create_task(client.post({}))
        await entered.wait()
        second = asyncio.create_task(client.post({}))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(first, second)
        assert maximum == 1
    with pytest.raises(ModelTransportError, match="closed"):
        await client.post({})
