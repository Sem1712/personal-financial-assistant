import json
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage

from personal_financial_assistant.classification import EvidenceSnapshot
from personal_financial_assistant.classification.text_model import (
    TextModelDecisionProvider,
)
from personal_financial_assistant.infrastructure.model_client import (
    ChatModelClient,
    ModelResponseError,
)


@pytest.mark.asyncio
async def test_adapter_sends_evidence_and_returns_untrusted_candidate() -> None:
    client = AsyncMock(spec=ChatModelClient)
    candidate = {
        "kind": "clarification_only",
        "reason": "Not enough evidence",
        "clarification_needed": "What was purchased?",
    }
    client.invoke.return_value = AIMessage(content=json.dumps(candidate))
    result = await TextModelDecisionProvider(client).decide(
        EvidenceSnapshot(items={"observation:1": "synthetic description"})
    )
    assert result == candidate
    messages = client.invoke.await_args.args[0]
    assert "observation:1" in messages[1].content
    assert "synthetic description" in messages[1].content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        AIMessage(content="not-json-sensitive"),
        AIMessage(content='{"kind":"a","kind":"b"}'),
        AIMessage(content="[]"),
        AIMessage(content='{"confidence":NaN}'),
        AIMessage(content="{}", response_metadata={"finish_reason": "length"}),
        AIMessage(content=[{"type": "text", "text": "{}"}]),
    ],
)
async def test_adapter_rejects_malformed_responses_without_exposing_body(
    response: AIMessage,
) -> None:
    client = AsyncMock(spec=ChatModelClient)
    client.invoke.return_value = response
    with pytest.raises(ModelResponseError) as error:
        await TextModelDecisionProvider(client).decide(
            EvidenceSnapshot(items={"id": "sensitive description"})
        )
    assert "sensitive" not in str(error.value)
