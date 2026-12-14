# Continuous Financial Operations (Milestone 19)

LekhaTrace adds a bounded operations layer to the existing modular monolith. It is continuous monitoring and work coordination, not autonomous accounting: the system creates operational events, work items, notifications, and recommendations. Existing invoice, voucher, journal, bank, ITC, and GST approval paths remain responsible for all consequential financial decisions.

## Architecture map

| Existing capability | Producer / persisted state | Operations integration |
|---|---|---|
| Invoice upload and intake | `documents` API, `DOCUMENT_UPLOADED` audit, M14 workflow | Upload persists an idempotent `INVOICE_UPLOADED` event in the same transaction; the handler calls the existing idempotent workflow creation service |
| Extraction and human review | processing jobs and review history | Bounded monitor emits `INVOICE_REVIEW_REQUIRED` for `EXTRACTED` and `NEEDS_REVIEW` jobs |
| Accounting workflow | M14 `AccountingWorkflow`/steps | Stale queued or processing workflows become work items; workflow creation remains M14 |
| Agent orchestration | M18 task/attempt/artifact records | Failed tasks become review work items; no automatic agent run or financial action is triggered |
| Financial intelligence | existing `ExceptionFinding` | Open/investigating findings become work items with existing severity and source references |
| Bank reconciliation | transactions/candidates/reconciliation | Unmatched/investigation/duplicate-candidate transactions become work items |
| GST/ITC and returns | reconciliation rows and versioned return preparation | Existing mismatch/pending decisions and old draft/review preparations become work items |
| Voucher approval | existing `PROPOSED` vouchers | Drafts awaiting human approval become work items; no approval is issued |
| Audit and roles | `AuditLog`, company memberships | Work-item mutations and processed events are audited and tenant-role guarded |

The missing capabilities were durable operational events, retryable event claims, a unified review queue, work-item history, notifications, a bounded polling worker, and cross-module source navigation.

## Event lifecycle and handlers

Events are company-scoped, schema-versioned, idempotent and retained. They store source IDs and safe metadata, not document contents, secrets, or filesystem paths. Status moves through `PENDING` → `PROCESSING` → `COMPLETED`, with `RETRY_PENDING` and `DEAD` outcomes. Each claim has a worker ID, expiration, attempt count, and bounded exponential retry delay (5 seconds doubling to a one-hour cap; five attempts maximum). A dead-letter event creates a high-priority `AGENT_FAILURE` work item for human attention.

The fixed handler registry validates event type and expected source model, then rechecks that the source record belongs to the event company. `INVOICE_UPLOADED` invokes the existing M14 idempotent workflow creation. Other supported events create/update a work item. The worker never dispatches an arbitrary function from event payload data. The upload API is the direct business event producer; the monitor emits other events from durable source states.

## Work items and priorities

Work items use a stable company/type/source key. Repeated events update one unresolved item. Source-version changes update it and are recorded in history; a changed source reopens a resolved/dismissed item, while mere aging does not. Resolved history is retained. Work-item notes, assignment, status, and manual priority changes are auditable. Assignment validates active company membership; only owner, accountant, and CA reviewer roles can mutate items.

Priority is deterministic and explained: explicit `CRITICAL` finding severity is critical; stalled workflows of at least a day, failed agents, voucher approvals, and explicitly high-severity financial/GST findings are high; unresolved work aged 14 days is high and 7 days medium; incomplete evidence is medium; otherwise low. Available amount impact is not currently used because the monitored source records do not consistently provide a safe comparable impact. No filing deadlines or AI confidence are used. Users may override priority, and the override persists until a source change.

## Monitoring and investigation

Each company cycle executes indexed, status-filtered queries with bounded result limits (up to 200 records per category). It checks unreviewed extraction, stalled workflow, unresolved findings, unmatched bank rows, GST mismatch/pending decisions, failed agent tasks, proposed vouchers, and draft/review GST preparations untouched for seven days. Stable event fingerprints make repeated cycles safe; event IDs change on source version or priority age-band changes.

The investigation service follows only real tenant-scoped record IDs. Invoice review links document → invoice → vendor, line classifications, voucher, GST reconciliation and available GSTR-2B record. Bank investigations link transactions → existing candidates → journal and confirmed reconciliation. Financial findings link only whitelisted records in their persisted `related_records_json`. Relationships are returned with provenance and are not merged or written back to accounting records.

## Worker, lease, and deployment

Start the worker separately from the API after applying migrations through the deployment's normal controlled procedure:

```powershell
cd D:\wildcatter\backend
python -m app.workers.operational_worker
```

Stop with Ctrl+C or the process supervisor's SIGTERM. `OPERATIONS_POLL_SECONDS` (5–3600, default 30) and `OPERATIONS_BATCH_SIZE` (1–100, default 25) bound polling. The worker is separate so API startup does not silently start a second scheduler or modify databases. Production should run one or more worker processes against PostgreSQL; row locking with `FOR UPDATE SKIP LOCKED` partitions event claims, and lease-owner fencing prevents a stale worker from committing after its lease was reclaimed. Work-item uniqueness and event idempotency remain the final duplicate guards.

SQLite's `FOR UPDATE` is ineffective across processes. The in-process claim lock only protects threads in one process; use exactly one SQLite worker process for development. PostgreSQL concurrency behavior has not been runtime-tested in this environment. Worker health and history are company-scoped and expose counts/statuses and safe error categories, not lease internals or payload secrets.

The polling worker bounds each company cycle, recovers expired leases, and handles each event failure independently. It exits cleanly on SIGINT/SIGTERM. There is no distributed scheduler, external queue, or automatic migration. Monitoring creates no AI calls; M18's read-only Copilot now has registered operational queue/explanation tools, and can only summarize persisted work items. No M19 worker automatically retries or executes Gemini analysis.

## Notifications, APIs, and approval boundaries

High/critical work generates idempotent user-specific in-app notifications for company owners, accountants, and CA reviewers. Notifications retain read state and navigate to the relevant existing workspace and work item. No email, messaging, or external notification channel is configured.

Authenticated `/api/v1/operations` endpoints expose overview counts, paginated work items, details/investigations/history, role-checked patch operations, event status, worker health/history, and user-specific notifications/read state. Clients cannot enqueue arbitrary events or run jobs. Voucher approval, journal posting/reversal, bank confirmation, ITC decisions, return approval, and filing remain exclusively in their existing services.

## Known limitations

- The monitor is a bounded polling scan, not database change-data capture; source categories are checked on each poll.
- Events for several sources are produced when monitoring observes their durable state, not synchronously at every source mutation.
- `GST_PREPARATION_STALE` uses a documented seven-day inactivity rule, not a legal deadline or source-hash freshness comparison.
- Work-item due dates are supported in storage but no internal deadline policy is configured.
- Assignment and priority are editable; the operations UI currently offers status actions, navigation, and notifications, while assignment/priority/notes are available through the validated API.
- Runtime browser, authenticated API, PostgreSQL multi-worker, and live AI behavior remain unverified here. Synthetic service tests cover idempotency, retry/dead-letter, lease recovery, tenant isolation, and the worker cycle.
