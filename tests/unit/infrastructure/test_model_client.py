import asyncio
import json
import logging
from collections.abc import AsyncIterator
from unittest.mock import patch

import httpx
import pytest
from langchain.chat_models import init_chat_model
from langchain_core.messages import HumanMessage
from langsmith import get_tracing_context
from pydantic import SecretStr, ValidationError

from personal_financial_assistant.classification import EvidenceSnapshot
from personal_financial_assistant.classification.text_model import (
    configured_decision_provider,
)
from personal_financial_assistant.infrastructure.model_client import (
    ChatModelClient,
    ModelConfigurationError,
    ModelResponseError,
    ModelTimeoutError,
    ModelTransportError,
)
from personal_financial_assistant.infrastructure.settings import Settings


def settings(url: str = "http://127.0.0.1:1234/v1") -> Settings:
    return Settings(
        database_url=SecretStr("postgresql+asyncpg://user:password@localhost/db"),
        model_base_url=url,
        model_provider="openai",
        model_name="synthetic",
    )


def completion(content: str = "{}") -> dict[str, object]:
    return {
        "id": "synthetic",
        "object": "chat.completion",
        "created": 0,
        "model": "synthetic",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ],
    }


@pytest.mark.parametrize(
    "url",
    [
        "http://user:password@127.0.0.1:1234/v1",
        "http://127.0.0.1:1234/v1?x=1",
        "http://127.0.0.1:1234/v1#x",
        "http://127.0.0.1:0/v1",
        "file://127.0.0.1:1234/v1",
    ],
)
def test_model_url_rejects_invalid_or_sensitive_parts(url: str) -> None:
    with pytest.raises(ValidationError) as error:
        settings(url)
    assert "password" not in str(error.value)
    assert "password" not in repr(error.value.errors())


def test_model_url_uses_trusted_configuration_for_locality() -> None:
    assert settings("https://example.invalid/v1").model_base_url == (
        "https://example.invalid/v1"
    )


@pytest.mark.asyncio
async def test_model_factory_and_request_use_explicit_configuration() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=completion())

    with patch(
        "personal_financial_assistant.infrastructure.model_client.init_chat_model",
        wraps=init_chat_model,
    ) as factory:
        async with ChatModelClient(
            settings(), transport=httpx.MockTransport(handler)
        ) as client:
            response = await client.invoke([HumanMessage(content="synthetic evidence")])
        assert factory.call_args.args == ("synthetic",)
        assert factory.call_args.kwargs["model_provider"] == "openai"
        assert factory.call_args.kwargs["base_url"] == "http://127.0.0.1:1234/v1"
        assert factory.call_args.kwargs["max_retries"] == 0
        assert factory.call_args.kwargs["cache"] is False
    assert response.content == "{}"
    assert str(requests[0].url) == "http://127.0.0.1:1234/v1/chat/completions"
    body = json.loads(requests[0].content)
    assert body["model"] == "synthetic"
    assert body["messages"][0]["content"] == "synthetic evidence"
    assert body["temperature"] == 0
    assert requests[0].headers["accept-encoding"] == "identity"


@pytest.mark.asyncio
async def test_sensitive_inputs_are_not_traced_or_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    caplog.set_level(logging.DEBUG)
    tracing: list[object] = []

    def handler(_: httpx.Request) -> httpx.Response:
        tracing.append(get_tracing_context()["enabled"])
        return httpx.Response(200, json=completion("sensitive response"))

    async with ChatModelClient(
        settings(), transport=httpx.MockTransport(handler)
    ) as client:
        await client.invoke([HumanMessage(content="sensitive prompt")])
    assert tracing == [False]
    assert "sensitive prompt" not in caplog.text
    assert "sensitive response" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        "sensitive response",
        {"choices": []},
        {},
        {"choices": [{"message": None}]},
        {
            "choices": [
                {"message": {"role": "assistant", "content": "{}"}},
                {"message": {"role": "assistant", "content": "{}"}},
            ]
        },
    ],
)
async def test_malformed_envelope_is_sanitized(payload: object) -> None:
    async with ChatModelClient(
        settings(),
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)),
    ) as client:
        with pytest.raises(ModelResponseError) as error:
            await client.invoke([HumanMessage(content="sensitive prompt")])
    assert "sensitive" not in str(error.value)


@pytest.mark.asyncio
async def test_redirect_is_not_followed_and_errors_are_sanitized() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(302, headers={"Location": "http://192.0.2.1/secret"})

    async with ChatModelClient(
        settings(), transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(ModelTransportError) as error:
            await client.invoke([HumanMessage(content="sensitive description")])
    assert len(calls) == 1
    assert "sensitive" not in str(error.value)
    assert "192.0.2.1" not in str(error.value)


@pytest.mark.asyncio
async def test_large_response_is_rejected() -> None:
    class LargeStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"a" * 1_048_577

    async with ChatModelClient(
        settings(),
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, stream=LargeStream())
        ),
    ) as client:
        with pytest.raises(ModelTransportError):
            await client.invoke([HumanMessage(content="synthetic")])


@pytest.mark.asyncio
async def test_compressed_response_is_rejected() -> None:
    async with ChatModelClient(
        settings(),
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200, headers={"content-encoding": "gzip"}, content=b"synthetic"
            )
        ),
    ) as client:
        with pytest.raises(ModelTransportError):
            await client.invoke([HumanMessage(content="synthetic")])


@pytest.mark.asyncio
async def test_timeout_and_cancellation() -> None:
    entered = asyncio.Event()

    def deadline(_: float) -> asyncio.Timeout:
        return asyncio.timeouts.timeout(0.1)

    async def handler(_: httpx.Request) -> httpx.Response:
        entered.set()
        await asyncio.Event().wait()
        return httpx.Response(200)

    async with ChatModelClient(
        settings(), transport=httpx.MockTransport(handler)
    ) as client:
        with (
            patch(
                "personal_financial_assistant.infrastructure.model_client.asyncio.timeout",
                side_effect=deadline,
            ),
            pytest.raises(ModelTimeoutError),
        ):
            await client.invoke([HumanMessage(content="synthetic")])
        entered.clear()
        task = asyncio.create_task(client.invoke([HumanMessage(content="synthetic")]))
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
        return httpx.Response(200, json=completion())

    async with ChatModelClient(
        settings(), transport=httpx.MockTransport(handler)
    ) as client:
        first = asyncio.create_task(client.invoke([HumanMessage(content="one")]))
        await entered.wait()
        second = asyncio.create_task(client.invoke([HumanMessage(content="two")]))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(first, second)
        assert maximum == 1
    with pytest.raises(ModelTransportError, match="closed"):
        await client.invoke([HumanMessage(content="three")])


@pytest.mark.asyncio
async def test_missing_endpoint_never_uses_implicit_remote_default() -> None:
    config = Settings(
        database_url=SecretStr("postgresql+asyncpg://localhost/db"),
        model_name="synthetic",
        model_provider="openai",
    )
    with pytest.raises(ModelConfigurationError):
        async with ChatModelClient(config):
            pytest.fail("incomplete configuration opened")


@pytest.mark.asyncio
async def test_debug_mode_does_not_expose_model_data() -> None:
    with (
        patch(
            "personal_financial_assistant.infrastructure.model_client.get_debug",
            return_value=True,
        ),
        pytest.raises(ModelConfigurationError),
    ):
        async with ChatModelClient(settings()):
            pytest.fail("debug-enabled client opened")


@pytest.mark.asyncio
async def test_configured_provider_owns_client_and_reports_bad_configuration() -> None:
    config = settings()
    async with configured_decision_provider(config) as provider:
        assert provider is not None
    with pytest.raises(ModelTransportError, match="closed"):
        await provider.decide(EvidenceSnapshot(items={"id": "synthetic"}))

    incomplete = config.model_copy(update={"model_base_url": None})
    async with configured_decision_provider(incomplete) as invalid:
        assert invalid is not None
        with pytest.raises(ModelConfigurationError) as error:
            await invalid.decide(EvidenceSnapshot(items={"id": "synthetic"}))
    assert error.value.code == "provider_invalid_configuration"


@pytest.mark.asyncio
async def test_failed_client_initialization_closes_transport() -> None:
    closed = False

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise AssertionError("Unexpected request")

        async def aclose(self) -> None:
            nonlocal closed
            closed = True

    with (
        patch(
            "personal_financial_assistant.infrastructure.model_client.httpx.Client",
            side_effect=OSError("sensitive configuration"),
        ),
        pytest.raises(ModelConfigurationError) as error,
    ):
        async with ChatModelClient(settings(), transport=Transport()):
            pytest.fail("invalid configuration opened")
    assert closed
    assert "sensitive" not in str(error.value)
