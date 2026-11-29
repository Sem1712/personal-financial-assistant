# Quickstart: AI Classification Validation

Use synthetic transactions only. See the [service contract](./contracts/classification.md) and [data model](./data-model.md) for precise outcomes, recovery and concurrency rules.

## Prerequisites

- Python 3.15+, uv and the project's locked dependencies.
- A working Docker daemon for PostgreSQL testcontainers. A missing daemon is a failed prerequisite, not a passing integration check.
- Ordinary tests use controlled provider responses and do not require LM Studio or live financial data. Configure a trusted local endpoint and model only for a separately identified opt-in smoke test.

## Focused validation

After implementation creates the indicated tests, run:

```sh
uv run --locked pytest tests/unit/classification tests/unit/infrastructure/test_model_client.py tests/unit/ingestion tests/unit/rules tests/unit/transactions
uv run --locked pytest tests/integration/test_ai_classification.py tests/integration/test_ai_classification_concurrency.py tests/integration/test_ai_classification_import.py tests/integration/test_ai_classification_providers.py tests/integration/test_migrations.py
```

Verify:

1. At least 100 synthetic eligible occurrences preserve original observations and existing dimensions; valid decisions save the right metadata and explanation.
2. Confidence boundaries 0, 69.99, 70, 89.99, 90 and 100 produce the prescribed outcomes. Greater precision, out-of-range confidence, missing fields, invalid domain values and unknown evidence references are rejected without writes.
3. At least 20 conflicts cover unresolved deterministic rules, protected rules, overrides, populated dimensions and AI-identified cited contradictions, including an unresolved conflict on a fully classified occurrence. Different bank categories alone do not require review. A valid clarification-only response requests missing information without fabricated classifications or confidence; historical user annotations are not sent.
4. New imports enqueue work once; repeated imports and pending-to-booked reconciliation do not enqueue again. Test deterministic retry, unavailable/timeout provider, cancellation, interrupted work, explicit retry, stale lease and unknown commit while preserving the committed import.
5. Change target annotation or target/historical classification, source evidence, matching rules, selected history membership and overrides during an in-flight decision; verify stale output cannot commit. Exercise lock ordering and concurrent new historical occurrences without holding locks during provider I/O.
6. A controlled-response integration test exercises the generic chat-model adapter through the classification boundary, including request shape, valid/invalid responses and sanitized failures. Provider tests cover timeout, cancellation, configuration validation and disabled redirects/proxies. Configuration owners must ensure locality. A live model smoke test is optional and cannot determine the ordinary suite's reliability.
7. Test migration from an empty PostgreSQL database and a populated `0008` database containing representative imports, classifications, rules and pending work; verify preserved data and guarded downgrade.

Run the full required quality gates:

```sh
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pyright
uv run --locked pytest
```

Report missing or skipped required checks rather than claiming success. The complete suite may require browser prerequisites as well as Docker.

## Service-level acceptance flow

Using a migrated disposable PostgreSQL test database and controlled decision provider, import synthetic transactions with a deterministic category rule for one merchant and no category rule for another. Inspect the import's durable classification work: the rule-resolved category stays untouched while missing dimensions receive a valid AI decision; source observations remain unchanged.

Supply a 70% decision and check provisional metadata, then a separate 69.99% decision and inspect its clarification request. Submit a conflicting decision and verify review with no enrichment changes. Simulate an unavailable provider and verify import success plus a retryable failure. Simulate a lost commit acknowledgement, inspect current work and enrichment, and only then retry if no completed attempt exists.

## Human outcome exercise (SC-005)

Recruit at least five representative users or application consumers. Using the
controlled provider and separate initially unclassified synthetic occurrences, prepare
four recorded outcomes: confirmed, provisional, clarification required, and review
required. Ensure the first two save values and the latter two do not. Show each
participant the four inspected outcomes without coaching, and ask them to identify
each outcome and whether it saved classification values. Count a participant as
correct only if all four identifications and save/no-save answers are correct.

Report only the anonymized total number of participants and number correct; at least
four of five must be correct. Do not use real financial data or record individual
responses. If participants are unavailable, leave T047 incomplete and report the
exercise as not performed.
