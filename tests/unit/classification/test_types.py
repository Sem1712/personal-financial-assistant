import pytest

from personal_financial_assistant.classification import (
    EvidenceSnapshot,
    InvalidDecision,
    Proposal,
    validate_response,
)


def test_classification_proposal_preserves_exact_confidence_and_evidence() -> None:
    snapshot = EvidenceSnapshot(items={"observation:1": "synthetic"})
    decision = validate_response(
        {
            "kind": "proposal",
            "category": "groceries",
            "transaction_type": "expense",
            "budget_treatment": "ordinary",
            "confidence": "90.00",
            "reasoning": "Merchant sells food",
            "uncertainty": "Merchant may sell other goods",
            "evidence_refs": ["observation:1"],
            "contradictions": [],
        },
        snapshot,
    )
    assert isinstance(decision, Proposal)
    assert decision.confidence == "90.00"
    assert decision.evidence_refs == ("observation:1",)
    assert "synthetic" not in repr(snapshot)


def test_clarification_only_never_invents_classification() -> None:
    decision = validate_response(
        {
            "kind": "clarification_only",
            "reason": "Not enough evidence",
            "clarification_needed": "What was purchased?",
        },
        EvidenceSnapshot(items={}),
    )
    assert decision.kind == "clarification_only"
    assert "category" not in decision.model_fields_set


def test_invalid_response_does_not_expose_sensitive_values() -> None:
    with pytest.raises(InvalidDecision) as exc_info:
        validate_response(
            {"kind": "proposal", "category": "sensitive transaction description"},
            EvidenceSnapshot(items={}),
        )
    assert "sensitive transaction description" not in str(exc_info.value)


@pytest.mark.parametrize(
    "response",
    [
        {"kind": "clarification_only", "reason": " ", "clarification_needed": "Why?"},
        {
            "kind": "clarification_only",
            "reason": "Unknown",
            "clarification_needed": "Why?",
            "category": "invented",
        },
        {
            "kind": "clarification_only",
            "reason": "Unknown",
            "clarification_needed": "Why?",
            "evidence_refs": ["not-supplied"],
        },
    ],
)
def test_rejects_malformed_or_ungrounded_clarification(
    response: dict[str, object],
) -> None:
    with pytest.raises(InvalidDecision):
        validate_response(response, EvidenceSnapshot(items={}))


def test_evidence_snapshot_copies_its_input() -> None:
    source = {"observation:1": "original"}
    snapshot = EvidenceSnapshot(items=source)
    source["observation:1"] = "changed"
    assert snapshot.items["observation:1"] == "original"


@pytest.mark.parametrize("confidence", ["00", "1.001", "100.01", "-1", "NaN"])
def test_invalid_confidence_is_rejected(confidence: str) -> None:
    with pytest.raises(InvalidDecision):
        validate_response(
            {
                "kind": "proposal",
                "category": "groceries",
                "transaction_type": "expense",
                "budget_treatment": "ordinary",
                "confidence": confidence,
                "reasoning": "Synthetic",
                "uncertainty": "Synthetic",
                "evidence_refs": ["observation:1"],
                "contradictions": [],
            },
            EvidenceSnapshot(items={"observation:1": "synthetic"}),
        )
