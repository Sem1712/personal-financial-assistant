---

description: "Implementation tasks for AI transaction classification"
---

# Tasks: AI Transaction Classification

**Input**: [plan.md](./plan.md), [spec.md](./spec.md), [research.md](./research.md), [data-model.md](./data-model.md), [classification contract](./contracts/classification.md), and [quickstart.md](./quickstart.md)

**Tests**: Required by the constitution and feature acceptance criteria. Write each story's tests before its implementation and verify they fail for the intended missing behavior.

**Format**: `[ID] [P?] [Story] Description` — `[P]` identifies tasks that can run concurrently with other marked tasks in the same explicitly stated group, without shared-file edits or unfinished prerequisites.

## Phase 1: Setup

**Purpose**: Prepare the existing uv-managed project and classification boundary.

- [X] T001 Promote `httpx` to a runtime dependency with uv and update `pyproject.toml` and `uv.lock`.
- [X] T002 Create the documented classification package and public exports in `src/personal_financial_assistant/classification/__init__.py`.

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Provide durable records, provider-neutral types and the shared concurrency protocol needed by every story.

- [X] T003 [P] Add PostgreSQL migration tests for empty and populated `0008` upgrades, preservation, constraints and guarded downgrade in `tests/integration/test_migrations.py`.
- [X] T004 [P] Add isolated tests for provider-independent decision and evidence shapes and sanitized validation errors in `tests/unit/classification/test_types.py`.
- [X] T005 Implement durable SQLAlchemy work and attempt mappings in `src/personal_financial_assistant/infrastructure/models.py`, citing [data-model.md](./data-model.md) `AI classification work.occurrence ID`, `AI classification work.origin`, `AI classification work.import correlation ID`, `AI classification work.state`, `AI classification work.current attempt ID`, `AI classification work.request IDs`, `Classification attempt and outcome.ID`, `Classification attempt and outcome.Disposition`, `Classification attempt and outcome.terminal outcome`, `Classification attempt and outcome.confidence`, and `Classification attempt and outcome.rule references`.
- [X] T006 Add the reviewed Alembic revision after `0008_outcome_explanations` with keys, uniqueness, state checks, indexes and guarded downgrade in `alembic/versions/0009_ai_classification.py`, citing [data-model.md](./data-model.md) `AI classification work.occurrence ID`, `AI classification work.origin`, `AI classification work.import correlation ID`, `AI classification work.state`, `AI classification work.current attempt ID`, `AI classification work.request IDs`, `Classification attempt and outcome.ID`, `Classification attempt and outcome.Disposition`, `Classification attempt and outcome.terminal outcome`, `Classification attempt and outcome.confidence`, and `Classification attempt and outcome.rule references`.
- [X] T007 Define typed async provider, candidate, evidence, work and outcome contracts with safe representations in `src/personal_financial_assistant/classification/types.py`, citing [data-model.md](./data-model.md) `Classification attempt and outcome.Disposition`, `Classification attempt and outcome.proposal`, and `Evidence snapshot.evidence identifiers`.
- [X] T008 [P] Add PostgreSQL lock-order and concurrency tests covering import, rule, override and enrichment writers; mutate target/history evidence and matching membership during an in-flight decision and verify stale output cannot commit in `tests/integration/test_ai_classification_concurrency.py`.
- [X] T009 Implement the shared database write-coordination lock and bounded waits in `src/personal_financial_assistant/infrastructure/database.py`; preserve the total lock order in [data-model.md](./data-model.md).
- [X] T010 Integrate the shared lock into all rule and override mutation/evaluation transactions in `src/personal_financial_assistant/rules/storage.py` and into all enrichment writes in `src/personal_financial_assistant/transactions/enrichment.py`, including caller-owned in-session operations.
- [X] T011 Integrate the shared lock after the existing import advisory lock and before occurrence locks in `src/personal_financial_assistant/ingestion/service.py`, preserving import identity and commit behavior.

**Checkpoint**: Durable schema, public types and consistent writer coordination are in place; no model call holds a database lock.

---

## Phase 3: User Story 1 - Classify unresolved transactions (Priority: P1)

**Goal**: Preserve original evidence and populated dimensions while automatically saving valid, high-confidence classifications for missing dimensions.

**Independent Test**: Using a controlled provider and migrated PostgreSQL, classify synthetic unresolved transactions, including one with a rule-resolved category; inspect confirmed AI metadata, explanations, source observations and the no-call result for fully classified occurrences.

### Tests for User Story 1

- [X] T012 [P] [US1] Test current merchant resolution, missing evidence, separately normalized descriptions, history ordering, the 20-occurrence limit and omission of historical annotations in `tests/unit/classification/test_evidence.py`.
- [X] T013 [P] [US1] Test high-confidence persistence, protected populated dimensions, complete decisions, no-call eligibility and at least 100 synthetic occurrences in `tests/integration/test_ai_classification.py`.
- [X] T014 [P] [US1] Test automatic post-commit new-occurrence classification, rule-first ordering, duplicate imports and pending-to-booked reconciliation in `tests/integration/test_ai_classification_import.py`.

### Implementation for User Story 1

- [X] T015 [US1] Add a public, read-only current merchant/rule/evidence snapshot operation in `src/personal_financial_assistant/rules/evaluation.py` and export it from `src/personal_financial_assistant/rules/__init__.py`; do not mutate history or import another module's private implementation.
- [X] T016 [US1] Build source-labeled target and historical snapshots with stable references, explicit missing evidence and deterministic selection in `src/personal_financial_assistant/classification/evidence.py`, citing [data-model.md](./data-model.md) `Evidence snapshot.other occurrences` and `Evidence snapshot.evidence identifiers`.
- [X] T017 [US1] Validate complete untrusted proposals and clarification-only responses against their contracts, existing transaction domain validators and supplied evidence IDs in `src/personal_financial_assistant/classification/validation.py`, citing [data-model.md](./data-model.md) `Classification attempt and outcome.confidence`, `Classification attempt and outcome.proposal`, and `Evidence snapshot.evidence identifiers`.
- [X] T018 [US1] Implement atomic high-confidence finalization, evidence recheck, AI provenance and preservation of existing dimensions through the public in-session enrichment boundary in `src/personal_financial_assistant/classification/service.py`, citing [data-model.md](./data-model.md) `Classification attempt and outcome.Disposition` and `Classification attempt and outcome.proposal`.
- [X] T019 [US1] Implement selected-occurrence orchestration and the work claim/lease path in `src/personal_financial_assistant/classification/work.py`, citing [data-model.md](./data-model.md) `AI classification work.state`, `AI classification work.request IDs`, and `Classification attempt and outcome.ID`.
- [X] T020 [US1] Enqueue one automatic AI work item with each new occurrence and process successful deterministic work after import commit in `src/personal_financial_assistant/ingestion/service.py`, citing [data-model.md](./data-model.md) `AI classification work.origin`, `AI classification work.import correlation ID`, and `AI classification work.state`.
- [X] T021 [US1] Export typed selected-classification and inspectable summary operations in `src/personal_financial_assistant/classification/__init__.py` and preserve existing import result behavior in `src/personal_financial_assistant/ingestion/service.py`.

**Checkpoint**: Story 1 is independently testable with a controlled provider. This is a technical MVP, not a release-ready feature until the other P1 safeguards and the real provider are complete.

---

## Phase 4: User Story 2 - Handle uncertainty and conflicts (Priority: P1)

**Goal**: Persist medium-confidence suggestions provisionally and expose low-confidence and conflicting decisions for clarification or review.

**Independent Test**: Supply controlled decisions at each boundary and conflicting evidence; inspect the saved or unchanged enrichment and occurrence-specific outcomes without any user-facing review controls.

### Tests for User Story 2

- [X] T022 [P] [US2] Test 0, 69.99, 70, 89.99, 90 and 100 percent boundaries, greater precision and out-of-range confidence in `tests/unit/classification/test_confidence.py`.
- [X] T023 [P] [US2] Test at least 20 synthetic rule, override, existing-value and grounded AI contradictions, including an unresolved conflict on a fully classified occurrence, plus nonbinding bank-category differences and unknown evidence references in `tests/integration/test_ai_classification_conflicts.py`.
- [X] T024 [P] [US2] Test clarification-only responses without invented values or confidence, inspection of clarification and review results, no enrichment changes for either, and at least 100 synthetic high- and medium-confidence occurrences with exact saved metadata in `tests/integration/test_ai_classification_outcomes.py`.

### Implementation for User Story 2

- [X] T025 [US2] Implement exact-decimal confidence policy and review precedence in `src/personal_financial_assistant/classification/policy.py`, citing [data-model.md](./data-model.md) `Classification attempt and outcome.proposal` and `Classification attempt and outcome.Disposition`.
- [X] T026 [US2] Implement unresolved deterministic conflicts, including precedence over fully classified eligibility, and protected-value/rule/override and AI-cited contradiction detection in `src/personal_financial_assistant/classification/conflicts.py`; do not treat different bank categories alone as a conflict.
- [X] T027 [US2] Extend atomic finalization and inspectable outcomes for provisional, clarification-only, low-confidence and review decisions in `src/personal_financial_assistant/classification/service.py` and `src/personal_financial_assistant/classification/work.py`, citing [data-model.md](./data-model.md) `Classification attempt and outcome.Disposition` and `Classification attempt and outcome.proposal`.
- [X] T028 [US2] Expose service-level work inspection and outcome evidence without adding review or answer controls in `src/personal_financial_assistant/classification/__init__.py` and `src/personal_financial_assistant/classification/work.py`.

**Checkpoint**: Story 2 can be verified using controlled decisions independently of a live model.

---

## Phase 5: User Story 3 - Recover from invalid or unavailable decisions (Priority: P1)

**Goal**: Report validation, model and storage failures without losing committed imports or claiming an unknown outcome succeeded.

**Independent Test**: Inject malformed responses, unavailable service, confirmed rollback, cancellation and lost commit acknowledgement; inspect saved state and explicitly retry only after reconciliation.

### Tests for User Story 3

- [X] T029 [P] [US3] Test malformed/incomplete decisions, invalid values, misleading or missing evidence and sanitized errors in `tests/unit/classification/test_validation.py`.
- [X] T030 [P] [US3] Test PostgreSQL rollback, unknown commit, duplicate request/attempt IDs, inspected expired-running recovery, completion races and late provider responses in `tests/integration/test_ai_classification_recovery.py`.
- [X] T031 [P] [US3] Test import survival, deterministic retry, interrupted processing and occurrence-specific failure reporting in `tests/integration/test_ai_classification_import.py`.

### Implementation for User Story 3

- [X] T032 [US3] Complete fail-closed decision validation and sanitized rejection reasons in `src/personal_financial_assistant/classification/validation.py`, citing [data-model.md](./data-model.md) `Classification attempt and outcome.proposal`.
- [X] T033 [US3] Implement inspect-before-retry, stable request/attempt identity, atomic expired-running recovery and stale-token invalidation in `src/personal_financial_assistant/classification/work.py`, citing [data-model.md](./data-model.md) `AI classification work.state`, `AI classification work.request IDs`, `Classification attempt and outcome.ID`, and `Classification attempt and outcome.terminal outcome`.
- [X] T034 [US3] Implement confirmed rollback versus unknown commit and atomic outcome/enrichment persistence in `src/personal_financial_assistant/classification/service.py`, citing [data-model.md](./data-model.md) `Classification attempt and outcome.Disposition` and `AI classification work.state`.
- [X] T035 [US3] Route application-level deterministic retry through the classification coordinator so a successful retry advances automatic AI work, without a rules-to-classification dependency, in `src/personal_financial_assistant/classification/work.py` and existing retry entry points in `src/personal_financial_assistant/ingestion/service.py`.
- [X] T036 [US3] Report additive sanitized per-occurrence and aggregate classification statuses without converting committed import success into failure in `src/personal_financial_assistant/ingestion/service.py`, `src/personal_financial_assistant/cli.py`, and `src/personal_financial_assistant/ui/import_coordinator.py`.

**Checkpoint**: All P1 stories can be verified with deterministic providers and real PostgreSQL, including interruption and recovery.

---

## Phase 6: User Story 4 - Replace the decision provider safely (Priority: P2)

**Goal**: Supply an initial local LM Studio adapter behind the provider contract and prove equivalent substitutes retain all safeguards.

**Independent Test**: Exercise two controlled providers with equivalent valid and invalid responses, and test the LM Studio request/response contract without a live model.

### Tests for User Story 4

- [X] T037 [P] [US4] Test local-only configuration, no redirects/proxies, timeouts, cancellation, lifecycle, concurrency and sanitized HTTP failures in `tests/unit/infrastructure/test_model_client.py`.
- [X] T038 [P] [US4] Test controlled OpenAI-compatible envelopes, valid/malformed outputs and prompt/response privacy in `tests/unit/classification/test_lmstudio.py`.
- [X] T039 [P] [US4] Integration-test the actual LM Studio adapter through the classification boundary with controlled HTTP responses, including request shape, valid/invalid envelopes and sanitized failures; also test equivalent outcomes and failures across two controlled providers in `tests/integration/test_ai_classification_providers.py`.

### Implementation for User Story 4

- [X] T040 [US4] Add external model settings and strict literal-loopback endpoint validation in `src/personal_financial_assistant/infrastructure/settings.py` and `.env.example`.
- [X] T041 [US4] Implement lifecycle-owned async local HTTP transport with bounded concurrency, connect/read/write/pool and overall deadlines, no redirects or environment proxy routing, and sanitized failures in `src/personal_financial_assistant/infrastructure/model_client.py`.
- [X] T042 [US4] Implement the LM Studio provider adapter and controlled structured decision request/response parsing in `src/personal_financial_assistant/classification/lmstudio.py`, citing [data-model.md](./data-model.md) `Classification attempt and outcome.proposal` and `Evidence snapshot.evidence identifiers`.
- [X] T043 [US4] Wire the local provider into owned CLI and UI import lifecycles in `src/personal_financial_assistant/cli.py`, `src/personal_financial_assistant/ui/import_coordinator.py`, and `src/personal_financial_assistant/ingestion/service.py`; close resources, preserve per-occurrence failures, and document that trusted code injecting a replacement is responsible for local-data compliance and constitutional provider review.

**Checkpoint**: The real local provider is interchangeable with controlled substitutes; external providers remain subject to constitutional review.

---

## Phase 7: Polish & Cross-Cutting Concerns

- [X] T044 [P] Document local model setup, automatic post-commit latency, service-only review, privacy, failure inspection and explicit recovery in `README.md`.
- [X] T045 [P] Add regression coverage for CLI/UI sanitized summaries and unchanged import/detail behavior in `tests/unit/cli/test_ingest_command.py`, `tests/unit/ui/test_import_coordinator.py`, and `tests/integration/test_ui_imports.py`.
- [X] T046 Run the focused controlled-provider and PostgreSQL migration/concurrency/import checks in `specs/006-ai-transaction-classification/quickstart.md`; report unavailable services or skipped required checks explicitly.
- [ ] T047 Conduct the SC-005 task exercise with at least five representative users or application consumers using `specs/006-ai-transaction-classification/quickstart.md` and report anonymized aggregate results; at least four must distinguish the four outcome types.
- [X] T048 Run the full uv-managed Ruff lint/format, strict Pyright and pytest gates in `specs/006-ai-transaction-classification/quickstart.md`, and report failures or skips without claiming success.

---

## Dependencies & Execution Order

### Phase Dependencies

- Setup T001-T002 precedes the foundation. Foundational T003-T011 precedes implementation of every story; schema tests precede schema changes and lock tests precede lock changes.
- US1 T012-T021 provides the shared evidence and classification execution path. US2 and US3 implementation builds on that path; their tests can be authored after the foundation and before their respective implementations.
- US4 adapter implementation depends on the foundational provider types and can be developed alongside US1-US3 in separate files. Its end-to-end wiring T043 depends on the US1-US3 coordinator and recovery contracts.
- Polish and full quality gates follow all stories. Tests touching the same file or implementation tasks touching the same file must be serialized.

### User Story Dependencies

- **US1 (P1)**: Foundation only; independently demonstrable with a controlled provider.
- **US2 (P1)**: Depends on the US1 classification path; independently testable with controlled confidence and conflict inputs.
- **US3 (P1)**: Depends on the US1 work and persistence path; independently testable with injected failures.
- **US4 (P2)**: Provider contract depends on the foundation; real-provider wiring depends on US1-US3. Despite its story priority, the adapter is required for the specified release.

### Parallel Opportunities

- Foundation tests T003 and T004, and separately T008 once its design dependencies are understood, use different test files.
- US1 tests T012-T014, US2 tests T022-T024, US3 tests T029-T031, and US4 tests T037-T039 can each run in parallel within their respective groups.
- After the foundation, US4 T040-T042 may proceed alongside US1-US3 work when prerequisites are met; do not parallelize edits to shared settings, service, work or import files.
- T044 and T045 may proceed in parallel after the affected behavior is stable.

## Parallel Examples

### User Story 1

Write T012 evidence tests, T013 classification integration tests and T014 import tests concurrently; implement T015-T021 in dependency order.

### User Story 2

Write T022 boundary tests, T023 conflict tests and T024 outcome inspection tests concurrently; implement T025-T028 after the US1 path exists.

### User Story 3

Write T029 validation tests, T030 recovery tests and T031 import failure tests concurrently; serialize T032-T036 where they edit shared files.

### User Story 4

Write T037 transport tests, T038 adapter tests and T039 provider equivalence tests concurrently; implement settings and transport before T042-T043.

## Implementation Strategy

1. Complete setup and foundational tasks, verifying migration and lock invariants.
2. Deliver US1 with a controlled provider and validate the high-confidence path as a technical MVP.
3. Add US2 confidence/conflict handling and US3 explicit failure/recovery; do not release an unsafe partial classifier.
4. Add US4's local LM Studio provider and integration; test provider replacement with controlled responses.
5. Complete documentation, representative-user acceptance and all required uv quality gates. Use separately identified optional live LM Studio smoke tests only.

## Notes

- Every task uses an explicit path; model-field citations resolve to [data-model.md](./data-model.md) and its named entity/field.
- Do not introduce user-facing review controls, external financial-data transport, automatic retry after uncertain commit, or unrelated features.
- Test failures and unavailable PostgreSQL/model prerequisites must be reported, not silently skipped.

## Phase 8: Convergence

- [X] T049 CRITICAL: Distinguish an unconfirmed rollback from a confirmed rollback in `src/personal_financial_assistant/rules/storage.py` and `src/personal_financial_assistant/classification/work.py`; report uncertainty rather than `storage_rollback` when rollback fails, and add focused failure-path tests per Constitution II and FR-013 (contradicts).
- [X] T050 CRITICAL: Isolate invalid model configuration from database-only startup and migrations in `src/personal_financial_assistant/infrastructure/settings.py`, `src/personal_financial_assistant/ui/app.py`, `src/personal_financial_assistant/cli.py`, and `alembic/env.py`; report the actual model configuration error and occurrence-specific classification failure without permitting non-local model transport, with focused tests per Constitution II, FR-013 and T043 (contradicts).
- [X] T051 Handle pinned-connection busy and lost errors across selected classification and recovery in `src/personal_financial_assistant/classification/work.py`, preserving occurrence-specific failure or uncertainty and safe retry semantics; add focused tests per FR-012 and FR-013 (partial).
- [X] T052 Expose each classification attempt's occurrence-specific outcome, proposal or clarification and relevant reasoning through the inspection interface in `src/personal_financial_assistant/classification/work.py` and `src/personal_financial_assistant/classification/types.py`; test inspection after multiple attempts per FR-012 and T033 (partial).
- [X] T053 Extend the 100-occurrence reference-set test in `tests/integration/test_ai_classification.py` to verify every missing dimension's value, status, source, confidence and explanation while preserving prepopulated dimensions and original observations per SC-001 (partial).
- [X] T054 Extend `tests/integration/test_ai_classification_providers.py` to compare equivalent confirmed, provisional, review and failure outcomes across two controlled substitute providers per SC-006 and T039 (partial).
- [X] T055 Correct the unreachable expired-attempt assertion and test recovery racing with completion in `tests/integration/test_ai_classification_recovery.py`, including durable failure and stale-token behavior per T030 and T033 (partial).
- [ ] T056 Conduct the existing T047 human outcome exercise with at least five representative participants and report anonymized aggregate results in accordance with `specs/006-ai-transaction-classification/quickstart.md`; at least four must distinguish the four outcome types per SC-005 and T047 (missing).

## Phase 9: Convergence

- [X] T057 Preserve the original attempt evidence, or explicitly mark it unavailable, when recording an expired attempt in `src/personal_financial_assistant/classification/work.py` and `src/personal_financial_assistant/classification/service.py`; do not present a recovery-time snapshot as evidence supplied to the earlier attempt. Add a recovery test that changes evidence while the provider is in flight per FR-012 and T052 (partial).
- [X] T058 Reconcile late provider responses with the durable outcome of their original attempt in `src/personal_financial_assistant/classification/work.py`, reporting uncertainty if that outcome cannot be read and never applying obsolete results; test expired attempts after recovery per FR-012 and T033 (partial).
- [ ] T059 Complete the existing T047/T056 human outcome exercise with at least five representative participants and report anonymized aggregate results as described in `specs/006-ai-transaction-classification/quickstart.md`; at least four participants must distinguish all four outcome types per SC-005, T047 and T056 (missing).

## Phase 10: Convergence

- [ ] T060 Run the full uv-managed Ruff lint and format, strict Pyright, and pytest gates on the current implementation, including the T057 and T058 changes, and report any failures or skips per T048 (partial).
- [ ] T061 Complete the existing T047/T056/T059 human outcome exercise with at least five representative participants and report anonymized aggregate results as described in `specs/006-ai-transaction-classification/quickstart.md`; at least four participants must distinguish all four outcome types per SC-005, T047, T056 and T059 (missing).

## Phase 11: Generic text-model provider

The earlier completed tasks describe the original implementation and remain historical.
This phase supersedes their service-specific adapter, configuration and loopback validation.

- [X] T062 Update the specification, design and contract for a generic LangChain text-model decision provider and trusted local configuration.
- [X] T063 Replace the service-specific adapter with an async chat-model wrapper initialized via `init_chat_model`, preserving validation, bounded resources and sanitized failures.
- [X] T064 Rename configuration without aliases, update CLI and UI wiring, and document local setup and migration.
- [X] T065 Add controlled unit and integration tests and run applicable uv quality gates; report unavailable prerequisites and the outstanding human acceptance exercise.

Verification: the full suite passed 807 tests before the final initialization
cleanup change; afterward, 29 focused unit tests and 18 PostgreSQL provider/import
integration tests passed. Ruff formatting and strict Pyright passed. Full Ruff
lint still reports the pre-existing import-order error in
`tests/integration/test_merchant_rules_concurrency.py`. The human exercise in
T047/T056/T059/T061 remains unperformed, and T060 remains open because the
full lint gate has not passed.
