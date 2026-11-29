# Feature Specification: AI Transaction Classification

**Feature Branch**: `main` (unchanged; no branch-creation hook registered)

**Created**: 2026-11-28

**Status**: Ready for planning

**Input**: Classify transactions that deterministic rules cannot fully classify, using local AI and relevant transaction evidence; validate structured decisions, handle confidence and conflicts, and support future decision providers through a replaceable boundary.

## Clarifications

### Session 2026-11-29

- The initial implementation wraps a generic text-generating chat model using
  LangChain `init_chat_model`; LM Studio is deployment configuration rather than
  a provider-specific implementation.
- Model settings use generic names without legacy aliases. Trusted configuration
  owners are responsible for keeping financial data local; loopback enforcement
  is no longer required, but external providers remain unauthorized without
  constitutional review.

### Session 2026-11-28

- Q: How should the service determine which confidence scores qualify for automatic, provisional, or clarification handling? → A: Use fixed thresholds: at least 90% automatic, 70% to below 90% provisional, and below 70% clarification.
- Q: What financial context should the classifier receive beyond the transaction and matching transaction history? → A: None; use only transaction details, its annotation and matching history.
- Q: How should users be notified when a transaction needs clarification or review? → A: Record inspectable service-level requests and defer user-facing controls.
- Q: What status should an automatically saved, high-confidence AI classification have? → A: Confirmed with AI source; this does not imply user or bank approval.
- Q: When should the application run AI classification for newly imported transactions that deterministic rules leave incomplete? → A: Automatically after deterministic evaluation, without undoing a successful import if classification fails.
- Q: Which conflicting information should cause an AI classification to be flagged for review? → A: Flag conflicts with existing classifications or protected rules, unresolved deterministic rule conflicts, and AI-identified contradictions grounded in supplied evidence; differing bank categories alone do not automatically trigger review.
- Q: What should the model return when evidence is insufficient? → A: A clarification-only response without invented classifications.
- Q: What happens when all dimensions are populated but deterministic rules conflict? → A: Record review without calling the model.
- Q: How are decision providers supplied? → A: Trusted application code may inject a provider and is responsible for ensuring it complies with local-data and provider-review requirements.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Classify unresolved transactions (Priority: P1)

After deterministic classification has been evaluated, the application can use available evidence to suggest missing classification dimensions. A sufficiently confident, valid, non-conflicting decision is saved with its explanation and AI provenance, without changing original bank observations or rule-resolved dimensions.

**Why this priority**: It reduces manual classification work while keeping financial facts separate from model interpretation.

**Independent Test**: Evaluate a synthetic transaction with no applicable category rule and missing type and treatment, supply a valid high-confidence decision, and inspect its classification and source evidence.

**Acceptance Scenarios**:

1. **Given** a newly imported transaction with no applicable deterministic category and missing type and treatment, **When** deterministic evaluation succeeds and the AI returns a valid non-conflicting decision with confidence of 90%, **Then** the missing dimensions are saved as confirmed with AI source and confidence, and the AI explanation is available.
2. **Given** a transaction whose category was resolved by a deterministic rule but whose type is missing, **When** a valid AI decision agrees with the resolved category, **Then** only missing dimensions are saved; the existing category and its metadata remain unchanged.
3. **Given** available bank descriptions and categories, a normalized merchant, rules, relevant history and financial context, **When** classification is requested, **Then** the decision considers the available evidence with its source identified, and the result distinguishes the AI interpretation from recorded facts.
4. **Given** a transaction whose three dimensions are already populated and deterministic evaluation has no unresolved conflict, **When** evaluation completes, **Then** this feature does not request an AI decision or replace those dimensions.

---

### User Story 2 - Handle uncertainty and conflicts (Priority: P1)

The application distinguishes tentative classifications from decisions requiring clarification or review, so a user or consuming capability can see why automatic classification did not finish.

**Why this priority**: An uncertain or contradictory interpretation must not be presented as a verified financial fact.

**Independent Test**: Submit controlled decisions across confidence boundaries, then submit a conflicting decision, and inspect saved dimensions and separately available outcomes.

**Acceptance Scenarios**:

1. **Given** a valid non-conflicting decision with confidence of 70% or more but less than 90%, **When** classification completes, **Then** eligible missing dimensions are saved provisionally with AI source, confidence and explanation.
2. **Given** a valid non-conflicting decision with confidence below 70%, **When** classification completes, **Then** no classification dimensions are changed and an inspectable clarification request identifies the missing or ambiguous information.
3. **Given** an unresolved deterministic rule conflict, or a decision that disagrees with a populated dimension, an applicable confirmed rule or transaction-specific override, **When** classification is evaluated, **Then** it is flagged for review regardless of confidence and no classification dimensions are changed.
4. **Given** a decision that identifies a contradiction affecting its proposed classification and cites supplied evidence, **When** the decision is evaluated, **Then** it is flagged for review rather than silently resolved.
5. **Given** a clarification or review outcome, **When** an application consumer inspects it, **Then** the affected occurrence, reason for the outcome and relevant conflicting or missing evidence are available, along with any valid decision obtained.
6. **Given** linked observations with different bank categories and no other review trigger, **When** a valid high-confidence decision identifies no contradiction, **Then** differing bank categories alone do not prevent automatic persistence.
7. **Given** a decision claiming a contradiction but citing evidence not supplied to the provider, **When** it is validated, **Then** it is rejected and no classification or explanation changes.
8. **Given** insufficient evidence for a complete classification, **When** the provider returns a valid clarification-only response identifying the missing information, **Then** an inspectable clarification request is recorded without assigning a category, type, budget treatment or confidence.
9. **Given** all dimensions are populated and deterministic evaluation reports an unresolved rule conflict, **When** classification is evaluated, **Then** the conflict is recorded for review without a model call or enrichment changes.

---

### User Story 3 - Recover from invalid or unavailable decisions (Priority: P1)

The application rejects invalid AI output and reports service or storage failures without inventing a classification or losing a successfully imported transaction. A consumer can inspect the outcome and explicitly retry when safe.

**Why this priority**: Unvalidated model output and hidden failures would undermine trustworthy financial records.

**Independent Test**: Supply malformed, incomplete and domain-invalid decisions and simulate unavailable decision and storage services; inspect the outcome and retained transaction state.

**Acceptance Scenarios**:

1. **Given** an AI decision with an invalid transaction type, treatment, category, confidence or missing reasoning, **When** it is validated, **Then** the decision is rejected with a reason and no classification or explanation changes.
2. **Given** a successful import and an unavailable or timed-out decision service, **When** AI classification is attempted, **Then** the import remains available, the failure is reported for the occurrence and an explicit retry is possible.
3. **Given** a storage failure with confirmed rollback, **When** persistence fails, **Then** no part of the attempted classification or AI explanation is saved and the failure is reported.
4. **Given** a storage interruption whose commit outcome is unknown, **When** the attempt is reported, **Then** its outcome is identified as unknown and current state must be checked before retrying.
5. **Given** an expired running attempt, **When** its current state is inspected and explicit retry is requested, **Then** a new attempt can start and the old attempt cannot later save a decision.

---

### User Story 4 - Replace the decision provider safely (Priority: P2)

The application can obtain classification decisions through a stable capability whose local decision provider can later be replaced without changing the meaning of classifications, safeguards or outcomes.

**Why this priority**: It supports future provider choices without coupling financial rules to one model service.

**Independent Test**: Exercise the same controlled valid and invalid decisions through two substitute decision providers and compare all classification and failure outcomes.

**Acceptance Scenarios**:

1. **Given** the initial local decision provider, **When** an eligible transaction is classified, **Then** the decision and its evidence remain on the local system.
2. **Given** an alternative provider satisfying the same decision contract, **When** it returns equivalent decisions, **Then** validation, confidence handling and review outcomes remain equivalent.
3. **Given** a proposed provider that would send financial data outside the local system, **When** a provider change is considered, **Then** it is not enabled unless separately reviewed and approved under the project constitution.

### Edge Cases

- Confidence must be a percentage from 0 to 100 inclusive with at most two decimal places; out-of-range values and greater precision are rejected without rounding. Exactly 70% is medium and exactly 90% is high.
- A clarification-only response has no proposed category, type, treatment or confidence; an incomplete classification proposal is not a clarification-only response and is rejected.
- Missing descriptions, bank categories, merchants, history or financial context are identified as unavailable rather than fabricated. If available evidence is insufficient, the decision must request clarification or report a failure, not assume facts.
- Deterministic merchant or category conflicts are not bypassed by AI; their candidates and the conflict are preserved for review. A failed or unknown deterministic evaluation is not treated as a no-match.
- Bank categories are source evidence, not automatically authoritative classifications. A difference between bank categories, or between a bank category and a proposed category, does not by itself require review. An AI-identified contradiction grounded in supplied evidence does require review.
- An AI result that disagrees with any already populated dimension is a conflict even when that dimension is AI-sourced; this feature never replaces populated values.
- A user or rule may change a classification, override or applicable rule while a decision is being prepared. The decision must be checked against current state before saving; a changed result or newly conflicting evidence requires review or a fresh attempt.
- Repeated requests and overlapping imports must not create duplicate outcomes or silently overwrite prior classifications. Existing occurrence identity and reconciliation rules remain authoritative.
- Incomplete, malformed, unsupported or internally inconsistent decisions, including reasoning that does not identify supplied evidence and uncertainty, are rejected with an explicit reason; no partial classification is saved.
- Logs and error messages do not contain raw financial data, user notes, decision prompts or credentials.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: After a successful deterministic evaluation, the system MUST automatically attempt AI classification for newly imported occurrences with at least one unclassified dimension. An application consumer MUST also be able to request classification for selected existing occurrences after current deterministic evaluation. For fully classified occurrences, unresolved deterministic conflicts MUST be recorded for review before returning `not_eligible` for conflict-free occurrences; neither outcome changes enrichment or calls the model.
- **FR-002**: The system MUST NOT treat a failed or unknown deterministic evaluation as a no-match. It MUST report that outcome for the occurrence and allow explicit retry; successful imports MUST remain available.
- **FR-003**: The decision input MUST include available original transaction descriptions, bank-provided categories, normalized merchant identification, applicable merchant rules and their confirmation state, relevant historical transactions, and relevant financial context. Each item MUST retain its source and missing inputs MUST be identified as unavailable.
- **FR-004**: Relevant history MUST be limited to up to 20 most recent other occurrences of the same identified merchant; if no merchant is identified, use up to 20 most recent other occurrences with the same normalized description. Financial context MUST be limited to the target occurrence's amount, currency, date and booking state and any existing classification dimensions and user annotation. Historical user annotations MUST NOT be supplied. The system MUST NOT supply broader financial context. Neither selection may modify the source records.
- **FR-005**: The structured provider response MUST identify itself as either a classification proposal or a clarification-only response. A proposal MUST provide a nonempty category, transaction type, budget treatment, one overall confidence percentage, nonempty reasoning, references to supplied evidence, a nonempty uncertainty statement, and any contradictions affecting the proposal; each contradiction MUST include an explanation and references to supplied evidence. A low-confidence proposal MUST also identify information needed for clarification. A clarification-only response MUST identify the missing information and reason, MAY cite supplied evidence, and MUST NOT provide classification values or confidence.
- **FR-006**: Before any classification or explanation is persisted, the system MUST validate the entire response. A proposal MUST satisfy existing classification domain rules: category is nonempty text; type is expense, income, transfer or refund; treatment is ordinary, extraordinary or excluded; confidence is between 0 and 100 inclusive with at most two decimal places and no rounding; evidence references identify supplied evidence; and uncertainty and any identified contradiction have nonempty explanations. A clarification-only response MUST have a nonempty reason and missing-information request, contain no classification values or confidence, and cite only supplied evidence. Missing, malformed, unsupported or internally inconsistent output MUST be rejected with a reason and no partial changes.
- **FR-007**: For a valid, non-conflicting decision with confidence at least 90%, the system MUST save each previously unclassified dimension as confirmed with AI source and the decision's confidence, and save the AI explanation. AI-sourced confirmed status MUST NOT imply user or bank approval. Existing populated dimensions and their metadata MUST remain unchanged.
- **FR-008**: For a valid, non-conflicting decision with confidence at least 70% and below 90%, the system MUST save each previously unclassified dimension as provisional with AI source and the decision's confidence, and save the AI explanation. Existing populated dimensions and their metadata MUST remain unchanged.
- **FR-009**: For a valid, non-conflicting proposal below 70% or a valid clarification-only response, the system MUST leave all classifications and existing explanations unchanged and record an inspectable clarification request identifying the occurrence and information needed to proceed.
- **FR-010**: Regardless of confidence, the system MUST flag an occurrence for review and MUST NOT alter classifications or explanations when deterministic evaluation reports an unresolved merchant or category rule conflict, when a decision disagrees with a populated dimension, applicable user-confirmed rule or transaction-specific override, or when a valid decision identifies a contradiction affecting its proposal and cites supplied evidence. The outcome MUST identify the conflict and evidence, and proposed values if a valid decision was obtained. Different bank categories alone, or a bank category differing from the proposal, MUST NOT automatically trigger review.
- **FR-011**: Before saving, the system MUST recheck current classification dimensions, relevant overrides, rules and evidence. If changes affect the proposed result or create a conflict, it MUST leave classifications unchanged and report review or require a fresh attempt. AI-originated proposals MUST retain their origin and MUST NOT modify confirmed rules or bypass existing merchant-rule safeguards.
- **FR-012**: For each attempt, the system MUST provide an inspectable occurrence-specific outcome: confirmed, provisional, clarification required, review required, rejected, failed, or unknown. The outcome MUST include a valid proposal with its reasoning and confidence when present, or a valid clarification-only response when present, and the reason and relevant evidence for any clarification, review or rejection. Reported outcomes MUST distinguish saved classification from a proposal.
- **FR-013**: Decision-service unavailability, timeout, invalid responses and persistence errors MUST be reported explicitly for each affected occurrence without claiming success. The system MUST allow an explicit retry after a confirmed failure; when a commit outcome is unknown it MUST report uncertainty and require a current-state check before retrying. Classification dimensions and explanation MUST be saved together or not at all when rollback is confirmed.
- **FR-014**: Processing a new occurrence MUST NOT undo a successful import if AI classification fails. Reprocessing an occurrence MUST NOT duplicate an outcome for the same attempt, change source observations, or transfer classification to a distinct or ambiguously matched occurrence.
- **FR-015**: The decision capability MUST have a provider-independent contract so a substitute provider can supply decisions without changing domain validation, confidence handling or review behavior. The initial implementation MUST wrap a text-generating chat model initialized with LangChain `init_chat_model`; local LM Studio is configured through generic model parameters, not implemented as a distinct provider. Trusted application code MAY inject a provider and is responsible for verifying its compliance; arbitrary injected code is not sandboxed by this interface. Future providers require separate constitutional review and MUST NOT send financial data outside the local system without an approved constitutional change or exception.
- **FR-016**: Bank data, relevant history, user annotations and financial prompts MUST remain local. Errors and logs MUST NOT expose raw financial payloads, notes, prompts or credentials.
- **FR-017**: Clarification and review outcomes MUST be inspectable through service-level capabilities; user-facing notifications and controls are deferred. This feature MUST NOT silently apply an answer or approval; after an explicit user-directed correction or rule decision, a consumer MAY request a fresh evaluation under existing rules.

### Key Entities *(include if feature involves data)*

- **Transaction occurrence**: The existing retained financial occurrence, its original observations, and independent classification dimensions.
- **Classification evidence**: Source-labeled descriptions, bank categories, normalized merchant, applicable rules, selected history and financial context available for a decision.
- **Classification decision**: Proposed category, type, budget treatment, overall confidence, reasoning, and any identified missing or conflicting evidence.
- **Classification outcome**: An occurrence-specific attempt, its decision where valid, disposition, reasons and whether any values were saved.
- **Clarification or review request**: An inspectable outcome identifying unresolved information or conflict requiring a user-directed follow-up.
- **Decision provider**: A replaceable source of structured decisions operating under a common contract and local-data constraints.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: In a reference set of at least 100 synthetic eligible occurrences, every valid high- and medium-confidence decision yields the specified confirmed or provisional status, source, confidence and explanation for each missing dimension, without changing populated dimensions or original observations.
- **SC-002**: For decisions at 0%, 69.99%, 70%, 89.99%, 90% and 100%, 100% receive the specified clarification, provisional or confirmed outcome; every tested out-of-range or over-precision confidence is rejected.
- **SC-003**: In at least 20 synthetic cases covering unresolved deterministic conflicts, disagreements with confirmed rules, overrides or populated dimensions, and AI-identified contradictions citing supplied evidence, 100% are flagged for review without classification changes. In all tested cases where differing bank categories are the only difference and no review trigger applies, the difference alone does not block persistence.
- **SC-004**: In controlled tests of malformed or incomplete decisions, unavailable services, confirmed rollback and unknown storage outcomes, 100% report the correct outcome without falsely reporting a successful classification or losing the imported occurrence.
- **SC-005**: In a task exercise with at least five representative users or application consumers, at least four correctly distinguish a confirmed classification, provisional classification, clarification request and review flag using the recorded outcomes.
- **SC-006**: Across two controlled substitute decision providers returning equivalent decisions and failures, 100% of tested classification and failure outcomes are equivalent.

## Assumptions

- Existing transaction enrichment and merchant classification capabilities are prerequisites; their occurrence identity, deterministic rule precedence, override protection and source-data preservation remain in force. Deterministic rules currently address merchant and category, not type or budget treatment.
- Confidence is the decision provider's stated confidence, not a verified probability. High confidence maps to the existing confirmed status and does not imply user or bank verification.
- The same overall confidence applies to every dimension saved from a proposal. A proposal must be complete even if only some dimensions are missing, to detect disagreements; a provider may instead return clarification-only. Populated dimensions are never replaced by this feature.
- Relevant history and context selection are intentionally bounded to the criteria in FR-004. No external data source or financial calculations are needed.
- Review and clarification are service-level records and outcomes; dedicated user interface controls, conversational follow-up, automatic creation of merchant rules, retroactive bulk reclassification, analytics and purchase guidance are outside scope.
- Existing or newly supplied user corrections and rule decisions use existing capabilities; this feature does not itself approve or resolve a conflict. Retry is explicit except for initial evaluation of newly imported occurrences.
- The initial deployment configures local LM Studio through its OpenAI-compatible interface. Trusted configuration owners must ensure the endpoint is local; configuration alone does not enforce locality. Any future external provider, including OpenAI, is contingent on the constitution's provider review and local-data restrictions, not authorized by this specification alone.
