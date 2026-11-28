import pytest

from personal_financial_assistant.classification.policy import disposition_for
from personal_financial_assistant.classification.types import (
    EvidenceSnapshot,
    InvalidDecision,
    validate_response,
)


def proposal(confidence: str) -> dict[str, object]:
    return {
        "kind": "proposal",
        "category": "groceries",
        "transaction_type": "expense",
        "budget_treatment": "ordinary",
        "confidence": confidence,
        "reasoning": "Synthetic evidence",
        "uncertainty": "Synthetic uncertainty",
        "evidence_refs": ["observation:1"],
        "contradictions": [],
        "clarification_needed": "What was purchased?",
    }


@pytest.mark.parametrize(
    ("confidence", "expected"),
    [
        ("0", "clarification_required"),
        ("69.99", "clarification_required"),
        ("70", "provisional"),
        ("89.99", "provisional"),
        ("90", "confirmed"),
        ("100", "confirmed"),
    ],
)
def test_confidence_thresholds(confidence: str, expected: str) -> None:
    decision = validate_response(
        proposal(confidence), EvidenceSnapshot({"observation:1": "x"})
    )
    assert disposition_for(decision, has_conflict=False) == expected


@pytest.mark.parametrize("confidence", ["-0.01", "100.01", "69.999", "70.001", "NaN"])
def test_invalid_confidence_never_reaches_policy(confidence: str) -> None:
    with pytest.raises(InvalidDecision):
        validate_response(
            proposal(confidence), EvidenceSnapshot({"observation:1": "x"})
        )


def test_review_takes_precedence_over_confidence_and_clarification() -> None:
    evidence = EvidenceSnapshot({"observation:1": "x"})
    high = validate_response(proposal("100"), evidence)
    low = validate_response(proposal("0"), evidence)
    clarification = validate_response(
        {
            "kind": "clarification_only",
            "reason": "Unknown",
            "clarification_needed": "Why?",
        },
        evidence,
    )
    for decision in (high, low, clarification):
        assert disposition_for(decision, has_conflict=True) == "review_required"
    assert (
        disposition_for(clarification, has_conflict=False) == "clarification_required"
    )


def test_grounded_provider_contradiction_requires_review() -> None:
    candidate = {
        **proposal("100"),
        "contradictions": [
            {"explanation": "Conflicting evidence", "evidence_refs": ["observation:1"]}
        ],
    }
    decision = validate_response(candidate, EvidenceSnapshot({"observation:1": "x"}))
    assert disposition_for(decision, has_conflict=False) == "review_required"
