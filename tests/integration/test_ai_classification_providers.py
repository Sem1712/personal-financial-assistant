import json
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from personal_financial_assistant.classification import (
    DecisionProviderError,
    EvidenceSnapshot,
    classify_selected,
)
from personal_financial_assistant.classification.text_model import (
    TextModelDecisionProvider,
)
from personal_financial_assistant.infrastructure.model_client import (
    ChatModelClient,
    ModelConfigurationError,
)
from personal_financial_assistant.infrastructure.settings import Settings


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "status", "code"),
    [
        ("valid", "clarification_required", None),
        ("invalid", "rejected", "invalid_envelope"),
        ("unavailable", "failed", "provider_unavailable"),
    ],
)
async def test_real_adapter_through_classification(
    migrated_url: str, mode: str, status: str, code: str | None
) -> None:
    engine = create_async_engine(migrated_url)
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if mode == "unavailable":
            return httpx.Response(503, text="private response")
        decision = {
            "kind": "clarification_only",
            "reason": "Insufficient evidence",
            "clarification_needed": "What was purchased?",
        }
        content = (
            "private malformed response" if mode == "invalid" else json.dumps(decision)
        )
        return httpx.Response(
            200,
            json={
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
            },
        )

    settings = Settings(
        database_url=SecretStr("postgresql+asyncpg://user:password@localhost/db"),
        model_name="synthetic",
        model_provider="openai",
        model_base_url="http://127.0.0.1:1234/v1",
    )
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
                    "currency, booking_status, reconciliation_state) "
                    "VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed')"
                )
            )
        async with ChatModelClient(
            settings, transport=httpx.MockTransport(handle)
        ) as client:
            summary = await classify_selected(
                engine, [1], uuid4(), TextModelDecisionProvider(client)
            )
        item = summary.items[0]
        assert item.status == status
        assert item.outcome is not None and item.outcome.error_code == code
        assert "private" not in repr(item)
        body = json.loads(requests[0].content)
        assert body["model"] == "synthetic"
        assert "occurrence:1" in body["messages"][1]["content"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "status", "code"),
    [
        ("confirmed", "confirmed", None),
        ("provisional", "provisional", None),
        ("review", "review_required", None),
        ("clarification", "clarification_required", None),
        ("invalid", "rejected", "invalid_shape"),
        ("failed", "failed", "provider_failure"),
        ("timeout", "failed", "provider_timeout"),
        ("bad_config_code", "failed", "provider_invalid_configuration"),
    ],
)
async def test_two_injected_providers_obey_the_same_validation(
    migrated_url: str, mode: str, status: str, code: str | None
) -> None:
    engine = create_async_engine(migrated_url)

    def decision(evidence: EvidenceSnapshot) -> dict[str, object]:
        if mode == "failed":
            raise DecisionProviderError("private failure")
        if mode == "timeout":
            raise TimeoutError("private timeout")
        if mode == "bad_config_code":
            raise ModelConfigurationError("private", code="private payload")
        if mode == "invalid":
            return {"kind": "clarification_only", "reason": "private invalid"}
        if mode == "clarification":
            return {
                "kind": "clarification_only",
                "reason": "Insufficient evidence",
                "clarification_needed": "What was purchased?",
            }
        reference = next(key for key in evidence.items if key.startswith("occurrence:"))
        return {
            "kind": "proposal",
            "category": "groceries",
            "transaction_type": "expense",
            "budget_treatment": "ordinary",
            "confidence": "75" if mode == "provisional" else "90",
            "reasoning": "Synthetic evidence",
            "uncertainty": "Synthetic limitation",
            "evidence_refs": [reference],
            "contradictions": (
                [{"explanation": "Synthetic conflict", "evidence_refs": [reference]}]
                if mode == "review"
                else []
            ),
        }

    class First:
        async def decide(self, evidence: EvidenceSnapshot) -> object:
            return decision(evidence)

    class Second:
        async def decide(self, evidence: EvidenceSnapshot) -> object:
            return dict(decision(evidence))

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
                    "currency, booking_status, reconciliation_state) "
                    "VALUES (1, 1, '2025-01-01', -100, 'EUR', 'booked', 'confirmed'), "
                    "(2, 1, '2025-01-02', -200, 'EUR', 'booked', 'confirmed')"
                )
            )
        first = await classify_selected(engine, [1], uuid4(), First())
        second = await classify_selected(engine, [2], uuid4(), Second())
        assert first.items[0].status == second.items[0].status == status
        assert first.items[0].outcome is not None
        assert second.items[0].outcome is not None
        assert (
            first.items[0].outcome.error_code
            == second.items[0].outcome.error_code
            == code
        )
        assert (
            first.items[0].outcome.persisted_dimensions
            == second.items[0].outcome.persisted_dimensions
        )
        assert first.items[0].outcome.reason == second.items[0].outcome.reason
        assert [conflict.reason for conflict in first.items[0].outcome.conflicts] == [
            conflict.reason for conflict in second.items[0].outcome.conflicts
        ]
        first_decision = first.items[0].outcome.decision
        second_decision = second.items[0].outcome.decision
        if first_decision is None:
            assert second_decision is None
        else:
            assert second_decision is not None
            assert json.dumps(first_decision.model_dump(mode="json")).replace(
                "occurrence:1", "occurrence:target"
            ) == json.dumps(second_decision.model_dump(mode="json")).replace(
                "occurrence:2", "occurrence:target"
            )
        async with engine.connect() as connection:
            rows = (
                await connection.execute(
                    text(
                        "SELECT occurrence_id, dimension, value, status, source, confidence "
                        "FROM transaction_classification ORDER BY occurrence_id, dimension"
                    )
                )
            ).all()
            explanations = (
                (
                    await connection.execute(
                        text(
                            "SELECT ai_explanation FROM transaction_context ORDER BY occurrence_id"
                        )
                    )
                )
                .scalars()
                .all()
            )
        first_rows = [tuple(row)[1:] for row in rows if row.occurrence_id == 1]
        second_rows = [tuple(row)[1:] for row in rows if row.occurrence_id == 2]
        assert first_rows == second_rows
        assert len(first_rows) == (3 if mode in ("confirmed", "provisional") else 0)
        if first_rows:
            assert len(explanations) == 2
            assert explanations[0].replace("occurrence:1", "occurrence:target") == (
                explanations[1].replace("occurrence:2", "occurrence:target")
            )
        else:
            assert not explanations
        assert "private" not in repr(first.items[0])
    finally:
        await engine.dispose()
