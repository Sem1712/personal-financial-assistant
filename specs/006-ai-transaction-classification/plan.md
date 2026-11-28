# Implementation Plan: AI Transaction Classification

**Branch**: `main` (actual Git branch; feature selector `006-ai-transaction-classification`) | **Date**: 2026-11-28 | **Spec**: [spec.md](./spec.md)

**Input**: Feature specification from [spec.md](./spec.md)

## Summary

After deterministic rules finish for a new occurrence, classify missing dimensions using a bounded evidence snapshot and a provider-independent decision interface. The initial local LM Studio adapter returns structured decisions; the application validates them, detects conflicts, and records confirmed, provisional, clarification, review or failure outcomes without changing imported evidence. Durable per-occurrence work and atomic updates preserve import success, support explicit recovery and prevent stale or duplicate application.

## Technical Context

**Language/Version**: Python >=3.15, managed by uv.

**Primary Dependencies**: Existing SQLAlchemy async, asyncpg, Pydantic, Alembic and FastAPI; promote `httpx` to a runtime dependency for asynchronous model HTTP and update the uv lockfile.

**Storage**: Local PostgreSQL in Docker. Add a reviewed Alembic revision after `0008_outcome_explanations` for durable AI work and outcomes.

**Testing**: uv-managed pytest and pytest-asyncio; controlled HTTP responses, including an integration test of the actual LM Studio adapter; PostgreSQL testcontainers for transactions, concurrency, module integration and migrations; Ruff and strict Pyright.

**Target Platform**: Local single-user host with local PostgreSQL and a loopback LM Studio service; existing CLI and local web application.

**Project Type**: Local Python CLI and browser application with typed asynchronous in-process service boundaries.

**Performance Goals**: No specified latency target. Process new work sequentially by default, with finite model and database lock deadlines; never spawn unbounded tasks or hold database locks during a model request. Automatic classification runs after the import commits and may extend the import operation; report this operational impact.

**Constraints**: Financial data and prompts remain local; the initial adapter rejects remote endpoints. Trusted application code injecting a replacement is responsible for local-data compliance and constitutional provider review; arbitrary in-process code is not sandboxed. No raw financial logging, automatic purchases, user-facing review controls or silent retries. Preserve imported observations, existing populated dimensions and deterministic rule safeguards.

**Scale/Scope**: Single trusted local user; at most 20 relevant historical occurrences per decision. Acceptance includes at least 100 synthetic occurrences and 20 conflict cases; no production-volume guarantee is assumed.

## Constitution Check

*Pre-research gate: PASS. Post-design gate: PASS, contingent on the verification below; no exceptions proposed.*

| Principle | Design and verification |
|-----------|-------------------------|
| I. Boundaries | A focused classification module owns evidence selection, decisions, confidence policy and outcomes; rules owns deterministic decisions and exposes a public read-only snapshot boundary; transactions owns enrichment. Shared infrastructure owns the model transport, database and shared locking, not financial policy. |
| II. Simplicity | Reuse existing validation, occurrence identity and durable import work patterns; add only the provider seam, recoverable AI work and data needed for inspectable outcomes. Explicitly document failure and retry. |
| III. Async-first | Async database and HTTP I/O, explicit lifecycle and timeouts, sequential processing and cancellation cleanup. No transaction or shared lock is held during inference. |
| IV. Tests | Isolated unit tests and controlled model HTTP contract tests; PostgreSQL testcontainers for persistence, concurrency, recovery, imports and migration from empty and representative `0008` schemas. Live LM Studio smoke testing is optional and separate. |
| V. Financial reliability | Exact integer amounts and decimal confidence, no monetary float calculations; evidence remains distinguishable from AI interpretation; validate all output and protect existing classifications and confirmed decisions. |
| Technology/data | uv, Ruff, strict Pyright, async SQLAlchemy, Alembic and Docker PostgreSQL are required. Initial model traffic is loopback-only; no prompts, response payloads, notes or credentials in logs or errors. |
| Workflow | The specification defines inputs, outcomes, errors and acceptance; this plan specifies ownership, data, concurrency and tests. Full uv quality gates are required before merge. |

## Project Structure

### Documentation (this feature)

```text
specs/006-ai-transaction-classification/
├── spec.md
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/
│   └── classification.md
└── tasks.md             # generated later by /speckit-tasks
```

### Source Code (repository root)

```text
src/personal_financial_assistant/
├── classification/           # new service, decision validation and durable work
├── rules/                    # public read-only decision/evidence snapshot boundary
├── transactions/             # enrichment validation and atomic updates
├── infrastructure/           # shared model client, settings, locking and persistence
├── ingestion/service.py      # enqueue work with new occurrences, process after commit
├── cli.py                    # sanitized classification status summary
└── ui/                       # additive import outcome reporting; no review controls
alembic/versions/              # migration after 0008
tests/unit/                    # classification, model client and affected boundaries
tests/integration/             # real PostgreSQL, controlled provider, migration/import
```

**Structure Decision**: Keep model transport domain-neutral and financial classification policy in the new classification module. Extend existing public interfaces rather than importing another module's private functions. Update [README.md](../../README.md) with local model setup, automatic post-commit behavior, error reporting, recovery and privacy.

## Phase 0: Research

Resolved choices, alternatives and repository evidence are in [research.md](./research.md). There are no remaining `NEEDS CLARIFICATION` items.

## Phase 1: Design

1. Add durable AI work and immutable attempt outcomes. Enqueue one automatic work item per new occurrence in the import transaction alongside rule work; do not enqueue overlapping imports or booking reconciliation. Persist non-sensitive status codes and only the decision/evidence needed for inspectable outcomes, never raw model responses or prompts.
2. After import commit, process deterministic work first and then eligible AI work in bounded sequential batches. Unresolved rule conflicts produce review without a model call even when all dimensions are populated; failed, pending or unknown deterministic work does not become a no-match. Public deterministic retry integration must continue the automatic AI phase when a new occurrence's evaluation finally completes. Explicit requests for existing occurrences first evaluate current rules read-only, without applying rule changes, and then run the same AI path.
3. Build a consistent, source-labeled evidence snapshot, with up to 20 relevant occurrences selected by current merchant resolution or normalized-description equality and no historical user annotations. Request either a complete proposal or a clarification-only response through the provider interface. Accept no invented evidence references. Local model responses are untrusted; validate all fields and construct existing transaction enrichment inputs before writing.
4. Outside any database transaction, call the loopback-only provider with finite timeouts, bounded concurrency and cancellation-safe cleanup. On return, re-read and compare the complete decision-relevant snapshot under a shared write-coordination lock and occurrence lock. Extend relevant import, rules and enrichment writers to honor the documented total lock order, so concurrent data changes cannot slip between recheck and commit. Never hold the lock during model I/O.
5. In one transaction record the attempt and, only for a valid non-conflicting decision at or above 70%, apply all missing dimensions and AI explanation via the public transaction boundary. Preserve existing dimensions and their metadata. Distinguish low confidence, conflicts, invalid output, confirmed failures and unknown commit outcomes; require a state check before retrying an unknown commit.
6. Expose typed service operations for selected existing occurrences, inspection and explicit retry, with safe per-occurrence outcomes. Add sanitized import classification counts without turning committed imports into failures. No new HTTP or UI review controls are introduced.
7. Test threshold boundaries, clarification-only output, evidence validation, conflicting rules and source evidence, privacy, history selection, concurrent mutations, expired-lease retries, cancellation and commit uncertainty. Integration-test the actual LM Studio adapter against controlled HTTP responses and run both empty and populated migration upgrades against PostgreSQL.

Detailed schemas and transitions: [data-model.md](./data-model.md). Public service and provider contracts: [classification.md](./contracts/classification.md). Validation guide: [quickstart.md](./quickstart.md).

## Complexity Tracking

No constitutional violations or exceptions. The durable work record prevents committed imports from losing classification work; the shared coordination lock is necessary to protect the full cross-occurrence evidence snapshot. Existing import transactions may hold that lock for their duration, so contention and lock timeouts must be tested and reported.
