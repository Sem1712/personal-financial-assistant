# Research: AI Transaction Classification

## Existing boundaries and domain validation

- **Decision**: Add a classification service and use the public `transactions` enrichment boundary for the final atomic write. Extend `rules` with a public read-only evidence/snapshot operation instead of importing private evaluation helpers.
- **Rationale**: `transactions/enrichment.py` already validates independent dimensions, provenance, confidence strings and safe errors; `rules/evaluation.py` currently combines evaluation with category mutation. Merchant matching and category rule state belong to rules, not model transport.
- **Alternatives considered**: Implement AI in ingestion or the rule engine; rejected because it couples independent responsibilities. Call existing `evaluate_rules` for history; rejected because it changes categories.

## Decision provider and local transport

- **Decision**: Define a typed async provider contract returning untrusted structured decisions, with a shared domain-neutral HTTP transport and an LM Studio adapter using its OpenAI-compatible chat-completions endpoint. Promote the existing development `httpx` dependency to runtime, manage an async client explicitly, and use controlled mock transport in ordinary tests.
- **Rationale**: No existing model client is present; a provider seam allows replacement without changing domain validation. `httpx.AsyncClient` supplies async I/O and controlled transport tests. The adapter parses the provider envelope; the classification service validates the actual decision.
- **Alternatives considered**: Call LM Studio from transaction code or use synchronous network requests; rejected for coupling and event-loop blocking. A general multi-provider framework is unnecessary for the current requirement.

## Locality, cancellation and resource limits

- **Decision**: Configure the initial endpoint and model externally, permitting only literal loopback IP hosts, an expected HTTP scheme/path and no credentials, query, fragment, redirects or environment proxy routing. Set explicit connection/read/write/pool and overall deadlines; bound concurrent calls to one by default. Propagate cancellation and close owned resources.
- **Rationale**: Local financial payloads must not leave the host; redirect, proxy and DNS behavior could otherwise bypass a superficial localhost check. Explicit limits prevent a stalled local model from indefinitely consuming a request or holding shared resources.
- **Alternatives considered**: Accept arbitrary provider URLs, follow redirects, trust proxy environment variables or perform implicit automatic retries; rejected for privacy, reliability or recovery semantics.
- **Trust boundary**: Trusted application code may inject another provider and must verify its local-data compliance and obtain any required constitutional review. The in-process provider interface cannot sandbox arbitrary code; the initial LM Studio adapter itself enforces loopback-only transport.

## Import orchestration and recovery

- **Decision**: Create AI work with each new occurrence in the same import transaction, then process it only after successful deterministic evaluation and import commit. Preserve it across interruption; report pending, failed or unknown and allow explicit recovery. The existing CLI and UI process automatic work sequentially after commit with a bounded per-call timeout.
- **Rationale**: `ingestion/service.py` already commits source records and durable rule work before calling `rules.retry_work`. An in-memory list alone loses work after a crash. Awaiting bounded model calls after commit uses the existing owned process lifecycle and meets the explicitly selected automatic behavior without unmanaged background tasks; it can extend import completion time.
- **Alternatives considered**: Classify inside the import transaction (could roll back imported data); fire-and-forget tasks (lost on CLI exit); require a separate manually started worker (would not automatically attempt new work).

## Evidence selection and concurrent edits

- **Decision**: Use current read-only rule resolution to identify merchants in both target and historical occurrences. Select the most recent 20 other matches by transaction date descending and occurrence ID descending; if no target merchant resolves, match any nonblank individually normalized operation/detail field without concatenation. An unresolved merchant conflict goes to review. Reconstruct the full evidence snapshot before persistence under a shared short-lived write-coordination lock, then lock the target occurrence and compare snapshots.
- **Rationale**: Historical merchant IDs are not authoritative stored occurrence attributes; existing rule outcomes can be stale. Existing `rules` locking guards rule changes and target occurrence writes, but it does not prevent concurrent writes to historical evidence or insertion of a new matching history occurrence. All relevant writers must participate in one shared coordination protocol for the recheck to be meaningful.
- **Alternatives considered**: Reuse stale rule outcome merchant IDs, compare only the target's evidence revision, or keep locks while waiting for the model; these respectively select stale history, permit undetected changes, or block the application for external I/O.

## Conflict and confidence policy

- **Decision**: Reject malformed responses and references to unsupplied evidence first; a clarification-only response need not cite evidence. Report unresolved deterministic conflicts even when all dimensions are populated and without an AI proposal. Permit a separately identified clarification-only response without invented classifications or confidence. For a valid proposal, review any disagreement with populated dimensions, applicable confirmed rules or overrides, or any AI-identified contradiction citing supplied evidence. Otherwise use exact decimal thresholds 90 and 70.
- **Rationale**: The clarification explicitly distinguishes source category differences from conflicts and protects already populated values regardless of origin. Evidence references prove the AI cited supplied items, not that its interpretation is correct; the outcome must retain that limitation.
- **Alternatives considered**: Automatically treat every differing bank category as a conflict, or accept model labels and confidence without domain validation; both contradict the specification.

## Atomicity and unknown commits

- **Decision**: Record a unique attempt identifier, decision and outcome in the same transaction as any classification and explanation update; use durable work state to recover. A lost commit acknowledgement is `unknown` until inspected, never treated as rollback or success.
- **Rationale**: Existing rule and enrichment APIs explicitly distinguish rollback from unknown commit. Idempotent attempt identity prevents duplicate outcomes when recovering a repeated request.
- **Alternatives considered**: Persist proposal, classifications and outcome independently; creates partially applied decisions and misleading outcomes.

## Migrations and verification

- **Decision**: Migrate after `0008_outcome_explanations`, guard data-losing downgrade, and test upgrades from empty and populated `0008` databases using PostgreSQL testcontainers. Use deterministic provider responses and explicitly separate live smoke tests.
- **Rationale**: The constitution requires reviewed migrations, real PostgreSQL integration and controlled model tests; existing databases already contain classifications and rule work.
- **Alternatives considered**: Runtime table creation or SQLite integration tests; both violate the constitution.
