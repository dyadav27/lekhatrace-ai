# Agent evaluation — Milestone 18

## Evaluation method

The new supervisor was evaluated using synthetic company, membership, document, and workflow records in disposable file-backed SQLite databases. No customer records, uploaded business documents, Kaggle files, Gemini API, or external AI services were used.

## Measured checks

| Check | Result |
|---|---|
| Fixed seven-task plan (six specialists plus supervisor) created | Covered by `test_agent_plan_is_persistent_idempotent_and_proposal_only` |
| Attempt and artifact persisted for each deterministic adapter | Covered by the same focused test |
| Repeat execution avoids duplicate attempts/artifacts | Covered by the same focused test |
| Insufficient invoice data marked for review | Covered by the same focused test |
| Workflow transitions to existing review gate | Covered by the same focused test |
| Cross-company workflow listing rejected | Covered by `test_agent_task_listing_is_tenant_scoped` |

Exact pass/fail counts are reported from the command run at milestone completion; this document does not prestate results.

## Metrics not yet measurable

No production cohort or labelled truth set exists in this implementation to measure accuracy, task completion rate in production, evidence coverage rate, unsupported-claim rate, conflict detection recall, human override rate, provider retry rate, production failure rate, fallback frequency across deployments, or average latency. No baseline comparison or improvement claim is made. The new agents currently use deterministic adapters and report `provider_name=deterministic`; live AI performance is not evaluated.

## Follow-up evaluation cases

Before enabling an external model adapter, add synthetic cases for valid/malformed structured responses, missing and conflicting evidence, cross-company references, provider timeout/unavailability, invalid ledger/account candidates, and preservation of human decisions. Measure each dimension independently; do not collapse confidence dimensions into one score.
