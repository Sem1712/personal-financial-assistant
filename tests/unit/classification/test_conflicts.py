import pytest

from personal_financial_assistant.classification.conflicts import detect_conflicts
from personal_financial_assistant.classification.types import (
    ClarificationOnly,
    Dimension,
    EvidenceSnapshot,
    Proposal,
    validate_response,
)
from personal_financial_assistant.rules import (
    CategoryOverride,
    CategoryUnchanged,
    EntryKind,
    MerchantConflict,
    MerchantNoMatch,
    ProtectedCategory,
    RuleReference,
    RuleSnapshot,
)


def decision() -> Proposal | ClarificationOnly:
    return validate_response(
        {
            "kind": "proposal",
            "category": "groceries",
            "transaction_type": "expense",
            "budget_treatment": "ordinary",
            "confidence": "99",
            "reasoning": "Synthetic",
            "uncertainty": "Synthetic",
            "evidence_refs": ["observation:1"],
            "contradictions": [],
        },
        EvidenceSnapshot({"observation:1": "synthetic"}),
    )


def snapshot() -> RuleSnapshot:
    return RuleSnapshot(
        MerchantNoMatch(), CategoryUnchanged("no_rule"), None, (), (), (), "{}"
    )


@pytest.mark.parametrize(
    ("dimension", "value"),
    [
        ("category", "transport"),
        ("transaction_type", "income"),
        ("budget_treatment", "excluded"),
    ],
)
def test_populated_dimension_disagreements_require_review(
    dimension: Dimension, value: str
) -> None:
    assert detect_conflicts(snapshot(), {dimension: value}, decision())


def test_matching_populated_values_do_not_conflict() -> None:
    assert not detect_conflicts(
        snapshot(),
        {
            "category": "groceries",
            "transaction_type": "expense",
            "budget_treatment": "ordinary",
        },
        decision(),
    )


def test_unresolved_rule_conflict_requires_review_without_a_decision() -> None:
    ref = RuleReference(EntryKind.MATCHING_ENTRY, 1)
    rules = RuleSnapshot(
        MerchantConflict((ref,)),
        CategoryUnchanged("no_rule"),
        None,
        (),
        (),
        (),
        "{}",
    )
    assert detect_conflicts(rules, {}, None)[0].reason == "merchant_conflict"


def test_protected_rule_and_override_disagreements_require_review() -> None:
    reference = RuleReference(EntryKind.MERCHANT_DEFAULT, 1)
    rules = RuleSnapshot(
        MerchantNoMatch(),
        CategoryOverride("transport", 1),
        None,
        (),
        (),
        (ProtectedCategory(reference, "food"),),
        "{}",
    )
    conflicts = detect_conflicts(rules, {}, decision())
    assert {item.reason for item in conflicts} == {
        "override_conflict",
        "protected_rule_conflict",
    }
    assert reference in conflicts[1].rule_references
