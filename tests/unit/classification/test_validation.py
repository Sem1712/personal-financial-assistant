import pytest

from personal_financial_assistant.classification.types import (
    EvidenceSnapshot,
    InvalidDecision,
    Proposal,
)
from personal_financial_assistant.classification.validation import validate_decision

EVIDENCE = EvidenceSnapshot({"observation:1": "synthetic"})


def candidate() -> dict[str, object]:
    return {
        "kind": "proposal",
        "category": "groceries",
        "transaction_type": "expense",
        "budget_treatment": "ordinary",
        "confidence": "90",
        "reasoning": "Synthetic evidence",
        "uncertainty": "Synthetic uncertainty",
        "evidence_refs": ["observation:1"],
        "contradictions": [],
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("category", " "),
        ("category", "food\x00secret"),
        ("transaction_type", "purchase"),
        ("budget_treatment", "unlimited"),
        ("confidence", "100.01"),
        ("confidence", "70.001"),
        ("reasoning", "contains\x00secret"),
        ("uncertainty", " "),
        ("evidence_refs", ["not-supplied-secret"]),
        (
            "contradictions",
            [{"explanation": "secret", "evidence_refs": ["not-supplied-secret"]}],
        ),
        (
            "contradictions",
            [{"explanation": "bad\x00secret", "evidence_refs": ["observation:1"]}],
        ),
    ],
)
def test_invalid_proposal_is_rejected_without_disclosing_payload(
    field: str, value: object
) -> None:
    response = candidate()
    response[field] = value
    with pytest.raises(InvalidDecision) as error:
        validate_decision(response, EVIDENCE)
    assert "secret" not in str(error.value)


def test_low_confidence_requires_clarification() -> None:
    response = candidate()
    response["confidence"] = "69.99"
    with pytest.raises(InvalidDecision) as error:
        validate_decision(response, EVIDENCE)
    assert error.value.code == "missing_clarification"
    response["clarification_needed"] = "What was purchased?"
    assert validate_decision(response, EVIDENCE).kind == "proposal"


def test_clarification_only_must_not_include_values() -> None:
    response = {
        "kind": "clarification_only",
        "reason": "Not enough data",
        "clarification_needed": "What was purchased?",
        "category": "invented",
    }
    with pytest.raises(InvalidDecision):
        validate_decision(response, EVIDENCE)


def test_clarification_text_must_be_safe_to_persist() -> None:
    response = {
        "kind": "clarification_only",
        "reason": "Not enough data",
        "clarification_needed": "secret\x00",
    }
    with pytest.raises(InvalidDecision) as error:
        validate_decision(response, EVIDENCE)
    assert error.value.code == "invalid_domain"
    assert "secret" not in str(error.value)


def test_unknown_evidence_has_a_sanitized_reason() -> None:
    response = candidate()
    response["evidence_refs"] = ["private unknown reference"]
    with pytest.raises(InvalidDecision) as error:
        validate_decision(response, EVIDENCE)
    assert error.value.code == "unknown_evidence"
    assert "private" not in str(error.value)


def test_constructed_unvalidated_model_does_not_bypass_validation() -> None:
    response = Proposal.model_construct(
        kind="proposal",
        category="groceries",
        transaction_type="expense",
        budget_treatment="ordinary",
        confidence="1000",
        reasoning="synthetic",
        uncertainty="synthetic",
        evidence_refs=("observation:1",),
        contradictions=(),
    )
    with pytest.raises(InvalidDecision):
        validate_decision(response, EVIDENCE)
