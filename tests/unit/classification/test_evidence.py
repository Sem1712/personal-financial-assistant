from datetime import date

from personal_financial_assistant.classification.evidence import (
    HistoryCandidate,
    select_history,
)


def occurrence(
    occurrence_id: int,
    *,
    merchant_id: int | None = None,
    fields: tuple[str | None, ...] = ("shop",),
    day: int = 1,
) -> HistoryCandidate:
    return HistoryCandidate(occurrence_id, date(2025, 1, day), merchant_id, fields)


def test_history_uses_current_merchant_not_description_when_resolved() -> None:
    target = occurrence(1, merchant_id=7)
    candidates = [
        occurrence(1, merchant_id=7),
        occurrence(2, merchant_id=7, fields=("different description",)),
        occurrence(3, merchant_id=8, fields=("shop",)),
        occurrence(4, fields=("shop",)),
    ]
    assert [item.occurrence_id for item in select_history(target, candidates)] == [2]


def test_description_matching_uses_individual_nonblank_normalized_fields() -> None:
    target = occurrence(1, fields=(" Card  Payment ", " SHOP ", None, "  "))
    candidates = [
        occurrence(2, fields=("shop",)),
        occurrence(3, fields=("CARD PAYMENT SHOP",)),
        occurrence(4, fields=(None, "")),
        occurrence(5, fields=("card payment",)),
    ]
    assert [item.occurrence_id for item in select_history(target, candidates)] == [5, 2]
    assert not select_history(occurrence(1, fields=(None, " ")), candidates)


def test_history_is_limited_and_ordered_by_date_then_id_descending() -> None:
    target = occurrence(100)
    candidates = [occurrence(i, day=1 if i < 10 else 2) for i in range(1, 26)]
    selected = select_history(target, candidates)
    assert len(selected) == 20
    assert [item.occurrence_id for item in selected] == list(range(25, 5, -1))
