"""Fail-closed validation of untrusted classification decisions."""

from pydantic import ValidationError

from personal_financial_assistant.transactions import (
    ClassificationInput,
    EnrichmentUpdate,
)

from .types import (
    ClarificationOnly,
    EvidenceSnapshot,
    InvalidDecision,
    Proposal,
    validate_response,
)


def validate_decision(
    response: object, evidence: EvidenceSnapshot
) -> Proposal | ClarificationOnly:
    """Validate shape, evidence references, domain values and persistable text."""
    decision = validate_response(response, evidence)
    try:
        if isinstance(decision, Proposal):
            EnrichmentUpdate(
                category=ClassificationInput(
                    value=decision.category,
                    source="ai",
                    status="provisional",
                    confidence=decision.confidence,
                ),
                transaction_type=ClassificationInput(
                    value=decision.transaction_type,
                    source="ai",
                    status="provisional",
                    confidence=decision.confidence,
                ),
                budget_treatment=ClassificationInput(
                    value=decision.budget_treatment,
                    source="ai",
                    status="provisional",
                    confidence=decision.confidence,
                ),
            )
            text_values = [decision.reasoning, decision.uncertainty]
            text_values.extend(item.explanation for item in decision.contradictions)
            if decision.clarification_needed is not None:
                text_values.append(decision.clarification_needed)
        else:
            text_values = [decision.reason, decision.clarification_needed]
        for value in text_values:
            EnrichmentUpdate(ai_explanation=value)
    except ValidationError:
        raise InvalidDecision("invalid_domain") from None
    return decision
