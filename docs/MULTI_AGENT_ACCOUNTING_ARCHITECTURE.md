# Multi-agent accounting architecture (Milestone 18)

LekhaTrace AI remains a modular monolith. The M14 `AccountingWorkflow` is the durable supervisor; Milestone 18 adds tenant-scoped tasks, attempts, and immutable result artifacts beneath each existing workflow. It does not introduce a second workflow engine.

## Existing services and boundaries

| Area | Existing authority reused | Agent boundary |
|---|---|---|
| Invoice intake and OCR | document, invoice processing, field evidence services | Reads persisted structured results and verified quotations; does not re-extract |
| Vendor identity | company-scoped `Vendor` and invoice link | Reports the existing link or missing vendor; never creates or merges |
| Classification | Milestone 9 `InvoiceLineClassification` and account eligibility | Surfaces existing permitted line suggestions; never changes a human decision |
| GST and ITC | GST reconciliation, GSTR-2B, ITC decisions and return preparation | Reads persisted arithmetic/results; makes no legal eligibility decision |
| Banking | bank transaction and reconciliation candidate services | Finds bounded exact invoice-number narration candidates; does not score or confirm |
| Exceptions | financial intelligence `ExceptionFinding` | Reads open related findings; never merges or resolves |
| Human decisions | current invoice, accounting, GST, bank and voucher APIs | Remain in their existing authorized workspaces |
| Audit | existing `record_audit_event` and workflow steps | Agent plan and task cancellation are audited; attempts are persisted |

Existing AI provider behavior remains in the invoice extraction and classification services. The Milestone 18 adapters in this implementation use deterministic, database-backed inputs and mark `provider_name=deterministic`; no live model call is made by the new supervisor. This avoids representing fallback as AI output.

## Task lifecycle and artifacts

The fixed registry creates six specialist tasks (document understanding, vendor intelligence, accounting classification, GST intelligence, bank/reconciliation, and financial exception investigation) followed by the deterministic workflow supervisor. Dependency keys are persisted. Task creation is idempotent per company/workflow/agent version. Each execution persists an attempt before producing a validated artifact. Completed artifacts are retained if a later task fails. Artifact payloads use the strict Pydantic `AgentArtifact` schema and carry separate facts, interpretations, missing information, recommendations, source references, evidence references, categorical confidence dimensions, validation state, and human review state.

Evidence is accepted only when an `InvoiceFieldEvidence` row belongs to the active company, workflow document and invoice; the exact saved quote contains the extracted value. Source lookups are company-scoped. No raw document text or provider secret is copied into task snapshots. Provider metadata is allowlisted and artifacts are hashed.

## Decision, uncertainty and recovery rules

The supervisor is deterministic and has no arbitrary SQL, prompt, or tool execution input. Its outputs are informational proposals. Conflicts are preserved as source records rather than ranked by confidence; missing or inadequate data is made explicit and sent to review. Confidence dimensions are categories, never a composite numeric score.

Tasks and attempts are durable and retries retain earlier records. Re-running the plan skips completed and review-required tasks, so it does not overwrite decisions or duplicate accounting actions. Pending tasks may be cancelled with an audited role-gated API; running work is not cancellable. The current adapters are synchronous and database-bounded. `timeout_seconds` is persisted as policy metadata, but hard interruption of a running database operation is not implemented. A future external provider adapter must enforce its own transport timeout before registration.

The supervisor does not approve vouchers or returns, post journals, confirm bank matches, or file statutory returns. No agent endpoint calls those mutation paths. Existing workflow state and human gates remain authoritative.

## APIs, Copilot and review center

Authenticated company-scoped routes start the fixed plan, list workflow tasks, inspect task attempts/artifacts, retry eligible failures, and cancel not-yet-running tasks. Copilot's registered read-only workflow tool now includes persisted task statuses and artifact counts. The existing Workflow Center presents the Agent Review Center view and links users to invoice/accounting workspaces for decisions; it does not duplicate approval controls.

## Evaluation and known limitations

The focused synthetic tests cover idempotent plan execution, persistence, review-required state, and tenant-scoped listing. The evaluation document records only these measured implementation checks. Production completion, evidence coverage, unsupported-claim rate, override rate, retries, failures, and latency require real usage telemetry and a labelled evaluation set; no accuracy improvement is claimed.

Current limitations: except for reusing the existing evidence-grounded classification provider when its reviewed-input requirements are met, these adapters summarize persisted records rather than performing independent Gemini reasoning; exact invoice-number narration is intentionally conservative; conflict detection only compares explicit same-subject account/vendor IDs; execution currently runs synchronously in the authenticated request; a stale RUNNING task can be retried on the next plan request after its persisted timeout, but there is no background recovery scanner or hard interruption of active work. These limitations do not grant agents accounting authority.
