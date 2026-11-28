"""Owned, bounded HTTP transport for the local model endpoint."""

import asyncio
import math
from types import TracebackType
from typing import Self

import httpx

from .settings import Settings

_MAX_RESPONSE_BYTES = 1_048_576


class ModelTransportError(Exception):
    """A sanitized local-model transport failure."""


class ModelTimeoutError(ModelTransportError):
    """The local-model request exceeded its timeout."""


class LocalModelClient:
    """Own a loopback-only async client; callers must use its async context."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        overall_timeout: float = 120,
    ) -> None:
        try:
            self._url = Settings.validate_lmstudio_url(settings.lmstudio_url)
        except ValueError:
            raise ModelTransportError("Invalid local model URL") from None
        if not math.isfinite(overall_timeout) or overall_timeout <= 0:
            raise ModelTransportError("Invalid local model timeout")
        self._transport = transport
        self._overall_timeout = overall_timeout
        self._client: httpx.AsyncClient | None = None
        self._closed = False
        self._semaphore = asyncio.Semaphore(1)

    async def __aenter__(self) -> Self:
        if self._client is not None or self._closed:
            raise ModelTransportError("Local model client already opened or closed")
        self._client = httpx.AsyncClient(
            transport=self._transport,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(connect=5, read=60, write=10, pool=5),
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
        )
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

    async def post(self, payload: dict[str, object]) -> bytes:
        """Return a bounded response or a sanitized failure without logging payloads."""
        client = self._client
        if self._closed or client is None:
            raise ModelTransportError("Local model client is closed")
        try:
            async with (
                asyncio.timeout(self._overall_timeout),
                self._semaphore,
                client.stream("POST", self._url, json=payload) as response,
            ):
                if not 200 <= response.status_code < 300:
                    raise ModelTransportError("Local model returned an HTTP error")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > _MAX_RESPONSE_BYTES:
                        raise ModelTransportError("Local model response too large")
                return bytes(body)
        except TimeoutError, httpx.TimeoutException:
            raise ModelTimeoutError("Local model timeout") from None
        except httpx.RequestError, OSError:
            raise ModelTransportError("Local model unavailable") from None
