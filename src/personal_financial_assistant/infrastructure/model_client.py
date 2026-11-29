"""Lifecycle-owned async chat-model client."""

import asyncio
from collections.abc import AsyncIterator
from types import TracebackType
from typing import Self

import httpx
from langchain.chat_models import init_chat_model
from langchain_core.globals import get_debug, get_verbose
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration
from langsmith import tracing_context  # pyright: ignore[reportUnknownVariableType]
from openai import APIError, APITimeoutError
from pydantic import ValidationError

from .settings import Settings

_MAX_RESPONSE_BYTES = 1_048_576


class ModelTransportError(Exception):
    """A sanitized model transport failure."""


class ModelTimeoutError(ModelTransportError):
    """The model request exceeded its timeout."""


class ModelConfigurationError(Exception):
    """The model configuration is unavailable or invalid."""

    def __init__(self, message: str, *, code: str = "provider_not_configured") -> None:
        super().__init__(message)
        self.code = code


class ModelResponseError(Exception):
    """The model returned an invalid response."""


class _LimitedStream(httpx.AsyncByteStream):
    def __init__(self, stream: httpx.AsyncByteStream) -> None:
        self._stream = stream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        size = 0
        async for chunk in self._stream:
            size += len(chunk)
            if size > _MAX_RESPONSE_BYTES:
                raise ModelTransportError("Model response too large")
            yield chunk

    async def aclose(self) -> None:
        await self._stream.aclose()


class _LimitedTransport(httpx.AsyncBaseTransport):
    def __init__(self, transport: httpx.AsyncBaseTransport) -> None:
        self._transport = transport

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self._transport.handle_async_request(request)
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            await response.aclose()
            raise ModelTransportError("Unsupported model response encoding")
        if not isinstance(response.stream, httpx.AsyncByteStream):
            await response.aclose()
            raise ModelTransportError("Invalid model response stream")
        response.stream = _LimitedStream(response.stream)
        return response

    async def aclose(self) -> None:
        await self._transport.aclose()


class ChatModelClient:
    """Own a configured chat model and its bounded HTTP client."""

    def __init__(
        self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._sync_client: httpx.Client | None = None
        self._model: BaseChatModel | None = None
        self._closed = False
        self._semaphore = asyncio.Semaphore(1)

    async def __aenter__(self) -> Self:
        if self._client is not None or self._closed:
            raise ModelConfigurationError("Model client already opened or closed")
        settings = self._settings
        if (
            not settings.model_name
            or not settings.model_provider
            or not settings.model_base_url
        ):
            raise ModelConfigurationError(
                "Incomplete model configuration", code="provider_invalid_configuration"
            )
        if get_debug() or get_verbose():
            raise ModelConfigurationError(
                "Model debugging is not permitted",
                code="provider_invalid_configuration",
            )
        transport: httpx.AsyncBaseTransport | None = None
        try:
            transport = self._transport or httpx.AsyncHTTPTransport(
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
                trust_env=False,
            )
            self._client = httpx.AsyncClient(
                transport=_LimitedTransport(transport),
                trust_env=False,
                follow_redirects=False,
                headers={"Accept-Encoding": "identity"},
                timeout=httpx.Timeout(connect=5, read=60, write=10, pool=5),
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            )
            self._sync_client = httpx.Client(trust_env=False, follow_redirects=False)
            model = await asyncio.to_thread(
                init_chat_model,
                settings.model_name,
                model_provider=settings.model_provider,
                base_url=settings.model_base_url,
                api_key=settings.model_api_key.get_secret_value(),
                http_async_client=self._client,
                http_client=self._sync_client,
                max_retries=0,
                temperature=0,
                cache=False,
            )
            self._model = model
        except ValueError, TypeError, ImportError, ValidationError, OSError:
            raise ModelConfigurationError(
                "Invalid model configuration", code="provider_invalid_configuration"
            ) from None
        finally:
            if self._model is None:
                self._closed = True
                if self._client is not None:
                    await self._client.aclose()
                elif transport is not None:
                    await transport.aclose()
                if self._sync_client is not None:
                    await asyncio.to_thread(self._sync_client.close)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._closed = True
        if self._client is not None:
            await self._client.aclose()
        if self._sync_client is not None:
            await asyncio.to_thread(self._sync_client.close)

    async def invoke(self, messages: list[BaseMessage]) -> AIMessage:
        """Invoke the model without exposing prompts in tracing or exceptions."""
        if self._closed or self._model is None:
            raise ModelTransportError("Model client is closed")
        if get_debug() or get_verbose():
            raise ModelConfigurationError(
                "Model debugging is not permitted",
                code="provider_invalid_configuration",
            )
        try:
            async with asyncio.timeout(120), self._semaphore:
                with tracing_context(enabled=False):
                    result = await self._model.agenerate([messages])
                if len(result.generations) != 1 or len(result.generations[0]) != 1:
                    raise ModelResponseError("Invalid model response")
                generation = result.generations[0][0]
                if not isinstance(generation, ChatGeneration):
                    raise ModelResponseError("Invalid model response")
                message = generation.message
                if not isinstance(message, AIMessage):
                    raise ModelResponseError("Invalid model response")
                return message
        except TimeoutError, APITimeoutError, httpx.TimeoutException:
            raise ModelTimeoutError("Model timeout") from None
        except (
            ValueError,
            TypeError,
            ValidationError,
            IndexError,
            KeyError,
            AttributeError,
        ):
            raise ModelResponseError("Invalid model response") from None
        except APIError, httpx.HTTPError, OSError:
            raise ModelTransportError("Model unavailable or invalid response") from None
