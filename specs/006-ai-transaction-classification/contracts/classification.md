# Classification Service Contracts

These are typed in-process asynchronous interfaces for trusted application consumers, not new HTTP endpoints. Financial inputs and outputs are local and sensitive.

## Decision provider

`DecisionProvider.decide(evidence: EvidenceSnapshot) -> UntrustedResponse`

- A provider receives one source-labeled immutable snapshot and returns a structured candidate, not an accepted classification. The initial text-model adapter uses a LangChain chat model initialized with `init_chat_model`. Generic external settings configure the initial local LM Studio endpoint. Configuration is trusted and must keep financial data local; the adapter does not prove endpoint locality.
- A response has a discriminator: `proposal` or `clarification_only`. A proposal contains `category`, `transaction_type`, `budget_treatment`, `confidence` (exact decimal percentage serialized as a string), `reasoning`, `uncertainty`, `evidence_refs`, `contradictions` (each with explanation and supplied evidence references), and `clarification_needed` (required below 70%). Explicitly represent no contradictions with an empty list. A clarification-only response contains a nonempty `reason`, nonempty `clarification_needed` and optional `evidence_refs`; it must not contain classification values or confidence. References, if provided, must identify supplied evidence.
- Provider envelope errors, malformed candidate data, timeout and unavailable service produce typed sanitized failures. No raw prompt, response body, notes, credentials or sensitive values appear in exception text or logs. Cancellation propagates; client and connections are closed by their owner.
- The model's confidence and contradiction flags are interpretations, not verified probabilities or proofs. A valid reference only establishes that referenced evidence was supplied. Domain validation and all business decisions remain outside the provider.
- Provider injection is restricted to trusted application code, which is responsible for ensuring the implementation and its transport satisfy local-data constraints and any required provider review. The in-process interface does not sandbox arbitrary provider code or prove its locality. Test substitutes use synthetic data.

## Classification coordinator

`classify_selected(bind, occurrence_ids, request_id, provider) -> ClassificationSummary`

- Accept a bounded, nonempty selection of distinct existing occurrence IDs and a stable caller-supplied request ID. Evaluate current deterministic rules read-only first, without applying rule changes, then process eligible missing dimensions. Return an occurrence-specific item even if other selected items fail. Repeated request ID and occurrence ID return the same attempt/outcome without duplicate writes; a deliberate fresh request uses a new ID.
- An unresolved deterministic conflict returns `review_required` with evidence and no proposal, even when all dimensions are populated; only a fully classified occurrence without an unresolved conflict returns `not_eligible`. Neither case invokes AI. Rule evaluation failure or unknown is reported and does not invoke AI.
- Valid response handling, in order: reject malformed output or references not supplied in the snapshot; review protected-rule, existing-value, unresolved deterministic or AI-identified grounded contradictions; record a clarification-only response as `clarification_required`; otherwise classify a proposal `>=90` as confirmed, `>=70` and `<90` as provisional, and `<70` as clarification required. A clarification-only response need not cite evidence. Bank category differences alone do not trigger review.
- Save eligible missing dimensions and AI explanation atomically with the outcome. Never replace a populated dimension. A conflict or low-confidence result leaves all classification dimensions and existing explanations unchanged.

`inspect_classification_work(bind, *, occurrence_ids | import_correlation_id | request_id) -> tuple[WorkRecord, ...]`

- Return work state and every attempt's identifier, valid proposal if available, explanation/evidence as applicable, disposition, persisted dimensions and sanitized failure code. Inspectable outputs may contain sensitive local data and must not be logged.
- An expired attempt's original evidence is unavailable after recovery and is exposed as `None`; recovery-time evidence must not be attributed to that earlier attempt.
- `unknown` means the outcome could not be established; a caller must inspect current work and enrichment before retrying. An expired running lease requires inspection and explicit recovery.

`retry_classification_work(bind, work_ids, provider) -> ClassificationSummary`

- Retry selected pending/failed work or expired running work only after inspecting current state; first finish or retry deterministic work if necessary. An expired running attempt is rechecked under lock and, if still incomplete, atomically terminated and replaced with a new attempt and lease as specified in [data-model.md](../data-model.md). Completed outcomes are returned without reapplication; unknown commits are reconciled by reading attempt and work state before any new attempt.
- Return per-item `confirmed`, `provisional`, `clarification_required`, `review_required`, `rejected`, `failed`, `unknown`, `not_eligible`, or `pending` as applicable. A storage outage that prevents recording a failure is reported as unknown, not as confirmed rollback. Late model responses with an obsolete lease are discarded.
- A late response reports its own durable attempt outcome if available, `pending` while that attempt still awaits recovery, or `unknown` if its state cannot be established; it never reapplies the response.
- If storage cannot be read before retry, return `unknown` for each requested work ID with an unavailable occurrence ID; inspect the work once storage is available before retrying.

## Automatic import integration

- In the same transaction as a new occurrence and deterministic rule work, enqueue one automatic classification work item keyed to the occurrence and import correlation ID. Reimport or pending-to-booked reconciliation of an existing occurrence does not enqueue a new item.
- After successful import commit, the application coordinator processes rule work and then automatic classification sequentially. If deterministic evaluation is incomplete, report the classification as pending or unknown; an explicit coordinator retry re-evaluates rules before proceeding. A deterministic review conflict is reported even without a model decision.
- Extend the existing import result with an additive summary and per-occurrence statuses. CLI and UI may expose sanitized counts and warnings, but this feature adds no review or answer controls. Import success remains success when classification fails; post-commit model calls may delay completion of the import operation.

## Consistency and failure guarantees

- Construct/recheck evidence under the shared write-coordination protocol described in [data-model.md](../data-model.md); do not hold locks or database sessions over network calls. On changed evidence, return review or require a fresh attempt.
- Existing occurrence, classification and rule access must use public boundaries. The host assigns AI provenance; a provider cannot relabel its decision as user or rule origin.
- A known rollback leaves the attempted classification and explanation unchanged. Lost commit acknowledgement is `unknown`; read the persisted attempt, work and enrichment before retrying. Timeout, invalid decision, configuration errors and cancellation must never be reported as a successful classification.
