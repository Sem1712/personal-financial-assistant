import json

import httpx
import pytest
from pydantic import SecretStr

from personal_financial_assistant.classification import EvidenceSnapshot
from personal_financial_assistant.classification.lmstudio import (
    LMStudioProvider,
    ModelResponseError,
)
from personal_financial_assistant.infrastructure.model_client import LocalModelClient
from personal_financial_assistant.infrastructure.settings import Settings


@pytest.mark.asyncio
async def test_adapter_sends_evidence_and_returns_untrusted_candidate() -> None:
    requests: list[httpx.Request] = []
    candidate = {
        "kind": "clarification_only",
        "reason": "Not enough evidence",
        "clarification_needed": "What was purchased?",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(candidate)}}]}
        )

    settings = Settings(
        database_url=SecretStr("postgresql+asyncpg://user:password@localhost/db"),
        lmstudio_model="synthetic",
    )
    async with LocalModelClient(
        settings, transport=httpx.MockTransport(handler)
    ) as client:
        result = await LMStudioProvider(client, model="synthetic").decide(
            EvidenceSnapshot(items={"observation:1": "synthetic description"})
        )
    assert result == candidate
    body = json.loads(requests[0].content)
    assert body["model"] == "synthetic"
    assert body["response_format"] == {"type": "json_object"}
    assert "observation:1" in body["messages"][1]["content"]
    assert "synthetic description" in body["messages"][1]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content",
    [
        b"not-json-sensitive",
        b'{"choices": []}',
        b'{"choices":[{"message":{"content":"not-json-sensitive"}}]}',
        b'{"choices":[{"message":{"content":"{\\"kind\\":\\"a\\",\\"kind\\":\\"b\\"}"}}]}',
        b'{"choices":[{"message":{"content":"[]"}}]}',
        b'{"choices":[{"finish_reason":"length","message":{"content":"{}"}}]}',
        b'{"choices":[{"message":{"content":"{\\"confidence\\":NaN}"}}]}',
    ],
)
async def test_adapter_rejects_malformed_envelopes_without_exposing_body(
    content: bytes,
) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=content)

    settings = Settings(
        database_url=SecretStr("postgresql+asyncpg://user:password@localhost/db"),
        lmstudio_model="synthetic",
    )
    async with LocalModelClient(
        settings, transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(ModelResponseError) as error:
            await LMStudioProvider(client, model="synthetic").decide(
                EvidenceSnapshot(items={"id": "sensitive description"})
            )
    assert "sensitive" not in str(error.value)
