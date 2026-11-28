"""Disposition policy for validated decisions."""

from decimal import Decimal
from typing import Literal

from .types import ClarificationOnly, Proposal


def disposition_for(
    decision: Proposal | ClarificationOnly, *, has_conflict: bool
) -> Literal["confirmed", "provisional", "clarification_required", "review_required"]:
    """Apply review precedence and exact confidence thresholds to a validated decision."""
    if has_conflict or (isinstance(decision, Proposal) and decision.contradictions):
        return "review_required"
    if isinstance(decision, ClarificationOnly):
        return "clarification_required"
    confidence = Decimal(decision.confidence)
    if confidence >= 90:
        return "confirmed"
    if confidence >= 70:
        return "provisional"
    return "clarification_required"
