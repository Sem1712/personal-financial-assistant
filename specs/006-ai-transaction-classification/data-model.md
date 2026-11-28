# Data Model: AI Transaction Classification

## Existing records

- **Transaction occurrence and observation**: Existing occurrence identity, integer minor-unit amount, currency, date, booking/reconciliation state and linked bank operation, details and category remain unchanged. Preserve multiple linked observations separately.
- **Transaction classification and context**: Existing per-dimension values, status, source and exact decimal confidence, plus user annotation and AI/user explanations. Absence of a classification row means unclassified. Use existing validation and public transactional update.
- **Rule evaluation work and outcome**: Existing durable deterministic evaluation state and kind-qualified merchant/category results. A stored result is not assumed current when selecting history or rechecking evidence.

## AI classification work

Persistent work relates one occurrence to either its automatic new-import evaluation or an explicit selected-occurrence request. Fields: work ID, occurrence ID, origin (`new_import` or `explicit`), import correlation ID when applicable, state, current attempt ID and sanitized last error code. Uniquely constrain the automatic work item by occurrence and origin; repeated imports do not create a second automatic item. Explicit requests use caller-stable request IDs, scoped to their occurrence, to make repeated submission idempotent.

State transitions:

1. `awaiting_rules`: the occurrence is retained but deterministic evaluation is pending, failed or unknown. Do not invoke the provider.
2. `ready`: deterministic evaluation completed without an unresolved conflict, and at least one dimension is absent.
3. `running`: an attempt has an owner token and bounded lease; no database lock is held during the provider call.
4. `completed`: the attempt has a durable terminal outcome. Fully populated occurrences with no unresolved deterministic conflict are completed as `not_eligible` with no provider call; they are not described as an AI classification. An unresolved conflict takes precedence and yields `review_required`.
5. `failed`: an attempt has a confirmed provider, validation or storage failure. It can be explicitly retried after inspection.
6. `unknown`: the caller cannot establish commit outcome. Inspect the work and attempt by ID before deciding whether a new attempt is safe. Unknown may be a returned state rather than a durable database value when storage is unavailable.

An unresolved deterministic conflict records `review_required` without invoking the provider and without changing enrichment, even when all dimensions are populated. A crashed or cancelled request leaves work inspectable; an expired owner is not silently retried. After inspection and an explicit retry, lock and recheck the work and prior attempt: if it completed, return its outcome; otherwise, atomically invalidate the expired lease, record the old attempt as failed due to lease expiry, and create a new attempt and lease. A late old response cannot commit. An uncertain recovery commit is reported as unknown and inspected before another retry. Existing `rules.retry_work` remains a rules boundary; application consumers use the classification coordinator for automatic-work recovery so successful deterministic retry advances the AI phase. All in-repository retry entry points must be routed through that coordinator without a rules-to-classification dependency.

## Classification attempt and outcome

An attempt has a unique ID, work ID, occurrence ID, owner/lease identity, timestamps and exactly one terminal outcome. The outcome records:

- Disposition: `confirmed`, `provisional`, `clarification_required`, `review_required`, `rejected`, `failed`, or `not_eligible`; `unknown` is reported when persistence cannot be established.
- A validated proposal when one exists: category, transaction type, budget treatment, decimal confidence, reasoning, uncertainty, evidence references, contradiction statements and requested clarification information.
- A validated clarification-only response when supplied: reason, missing-information request and optional supplied-evidence references; no classification values or confidence.
- Source-labeled evidence needed to inspect a clarification or conflict, its reason and affected dimensions or rule references. Rule identities include kind and ID. A deterministic conflict may have no proposal.
- For a recovered expired attempt, the original provider evidence is unavailable and is exposed as such; a newly reconstructed snapshot belongs only to the replacement attempt.
- Which dimensions, if any, were saved and a sanitized failure/rejection code. Never store raw provider envelopes, prompts or exception payloads.

Outcomes and any enrichment changes commit together. A unique attempt ID prevents replay from duplicating an outcome; replay reads the existing outcome rather than reapplying enrichment. Per-attempt history is distinct from the existing current-value classification model. All stored decision/evidence data is sensitive local financial data and must not be logged.

### Constrained field identities

- `AI classification work.occurrence ID`: required occurrence reference; automatic work is unique per occurrence and origin.
- `Classification attempt and outcome.terminal outcome`: exactly one terminal outcome per completed attempt.
- `Classification attempt and outcome.confidence`: a proposal's exact decimal percentage from 0 to 100 inclusive, with at most two decimal places; absent for clarification-only responses.
- `Classification attempt and outcome.rule references`: kind-qualified rule identities, each comprising kind and ID.

## Evidence snapshot

An immutable snapshot for one attempt includes:

- Target occurrence facts: ID, date, exact amount in minor units, currency, booking and reconciliation states; each linked observation's original operation, details, bank category and booking state, with stable source identifiers.
- Current independent classifications and metadata, user annotation, normalized merchant decision, applicable rule references, values, revisions, enabled/confirmation/origin state, override, unresolved conflicts and deterministic outcome. Explicitly represent unavailable fields.
- Up to 20 other occurrences matching the currently resolved merchant; if no merchant resolves, use other occurrences with at least one matching nonblank normalized operation or details field. Resolve candidates using current public read-only rule evaluation. Order by transaction date descending, then occurrence ID descending; exclude the target. For each selected occurrence include only its occurrence facts, source-labeled descriptions and bank categories, and current classifications; exclude historical user annotations.
- Stable evidence identifiers scoped to this snapshot. Provider output may cite only these IDs; identifiers do not grant authority to overwrite evidence.

No broader budget, financial profile, external data or financial calculations are included. Before saving, rebuild the complete snapshot with the same ordering and compare its content, selected membership and rule decisions; an altered snapshot causes a review outcome or fresh attempt rather than a stale update.

## Concurrency and ownership

- Introduce a database-backed shared write-coordination lock with a single consistent acquisition order: the existing import advisory lock when importing, then shared coordination lock, then rules configuration lock if needed, then occurrence locks in ascending ID order. No other operation acquires the import advisory lock. Adopt this order for every relevant writer: new occurrences and observation/reconciliation changes, rule/merchant/override changes, and all transaction classification or context updates.
- The classifier holds the coordination lock only for snapshot construction or final recheck-and-write, never across model I/O; existing import transactions hold it until commit or rollback. Use bounded lock waits. Model calls use no active database session/transaction.
- On finalization, verify the lease token, rebuild current evidence under the lock, validate and apply only still-unclassified dimensions through the public in-session enrichment operation. Write the outcome and work state in the same transaction. Writers that change history, matching rules, the target or its annotation must not bypass the shared lock.
- Apply one exact confidence percentage to all dimensions written. `>=90` maps to confirmed, `>=70` and `<90` to provisional; `<70` leaves enrichment unchanged. Review takes precedence over confidence.

## Migration and validation

Add a reviewed Alembic migration after `0008_outcome_explanations`, including foreign keys, work/attempt identity uniqueness, valid state constraints and indexes for occurrence/import inspection. Preserve all existing data. Guard downgrade when it would discard AI outcomes or pending work. Test upgrade from an empty database and a representative populated `0008` database with retained observations, classifications, rules and pending rule work; use real PostgreSQL.
