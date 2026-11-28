"""Review triggers for deterministic and validated model decisions."""

from collections.abc import Mapping

from personal_financial_assistant.rules import (
    CategoryOverride,
    CategoryUnchanged,
    MerchantConflict,
    RuleSnapshot,
)

from .types import ClarificationOnly, ClassificationConflict, Dimension, Proposal


def detect_conflicts(
    rules: RuleSnapshot,
    existing: Mapping[Dimension, str],
    decision: Proposal | ClarificationOnly | None,
) -> tuple[ClassificationConflict, ...]:
    """Find review triggers without treating bank categories as authoritative."""
    conflicts: list[ClassificationConflict] = []
    if isinstance(rules.merchant, MerchantConflict):
        conflicts.append(
            ClassificationConflict(
                "merchant_conflict", rule_references=rules.merchant.candidates
            )
        )
    if (
        isinstance(rules.category, CategoryUnchanged)
        and rules.category.reason == "conflict"
    ):
        conflicts.append(
            ClassificationConflict(
                "category_conflict",
                dimensions=("category",),
                rule_references=rules.category_conflict_candidates,
            )
        )
    for pair in rules.blocked_conflicts:
        conflicts.append(
            ClassificationConflict(
                "blocked_rule_conflict",
                rule_references=(pair.ai_entry, pair.confirmed_entry),
            )
        )
    if not isinstance(decision, Proposal):
        return tuple(conflicts)
    dimensions: tuple[Dimension, ...] = (
        "category",
        "transaction_type",
        "budget_treatment",
    )
    for dimension in dimensions:
        current = existing.get(dimension)
        if current is not None and current != getattr(decision, dimension):
            conflicts.append(
                ClassificationConflict(
                    "existing_value_conflict", dimensions=(dimension,)
                )
            )
    if (
        isinstance(rules.category, CategoryOverride)
        and rules.category.value != decision.category
    ):
        conflicts.append(
            ClassificationConflict("override_conflict", dimensions=("category",))
        )
    for rule in rules.protected_categories:
        if rule.value != decision.category:
            conflicts.append(
                ClassificationConflict(
                    "protected_rule_conflict",
                    dimensions=("category",),
                    rule_references=(rule.reference,),
                )
            )
    for contradiction in decision.contradictions:
        conflicts.append(
            ClassificationConflict(
                "provider_contradiction",
                evidence_refs=contradiction.evidence_refs,
                explanation=contradiction.explanation,
            )
        )
    return tuple(conflicts)
