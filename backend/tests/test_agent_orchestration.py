"""Synthetic, disposable tests for persisted multi-agent coordination."""
from sqlalchemy import select

from app.models.accounting_workflow import AccountingWorkflow
from app.models.agent_orchestration import AgentTask, AgentTaskAttempt, WorkflowArtifact
from app.models.document import Document
from app.models.upload_operation import UploadOperation
from app.services.accounting_workflows import create_for_document
from app.services.agent_orchestration import execute_plan, list_tasks
from conftest import make_company, make_user


def _workflow(db, suffix, company_number):
    user = make_user(db, f"{suffix}@example.test")
    company = make_company(db, user, number=company_number)
    op = UploadOperation(company_id=company.id, uploaded_by_user_id=user.id, status="UPLOADED",
        staging_name=f".staging-{suffix}", storage_key=f"{company.id}/synthetic.pdf",
        sha256_hash=(suffix.encode().hex() + "0" * 64)[:64], file_size_bytes=32,
        original_filename="synthetic.pdf", mime_type="application/pdf", page_count=1)
    db.add(op); db.flush()
    doc = Document(company_id=company.id, upload_operation_id=op.id, uploaded_by_user_id=user.id,
        original_filename="synthetic.pdf", mime_type="application/pdf", file_size_bytes=32,
        sha256_hash=op.sha256_hash, storage_path=op.storage_key, page_count=1, ingestion_status="UPLOADED")
    db.add(doc); db.commit()
    workflow = create_for_document(db, company_id=company.id, document_id=doc.id, user_id=user.id)
    db.commit()
    return user, company, doc, workflow


def test_agent_plan_is_persistent_idempotent_and_proposal_only(db):
    user, company, _, workflow = _workflow(db, "agents", 71)
    tasks = execute_plan(db, company_id=company.id, workflow_id=workflow.id, actor_id=user.id)
    assert len(tasks) == 7
    assert len(db.execute(select(AgentTaskAttempt).where(AgentTaskAttempt.company_id == company.id)).scalars().all()) == 7
    artifacts = db.execute(select(WorkflowArtifact).where(WorkflowArtifact.company_id == company.id)).scalars().all()
    assert len(artifacts) == 7, [(task.agent_name, task.status, task.error_category, task.safe_error_message) for task in tasks]
    assert all(a.payload_json["provider_name"] == "deterministic" for a in artifacts)
    assert all(a.human_review_status in {"PENDING", "NOT_REQUIRED"} for a in artifacts)
    assert db.execute(select(AgentTask).where(AgentTask.company_id == company.id,
        AgentTask.task_key == "DOCUMENT_UNDERSTANDING")).scalar_one().status == "REVIEW_REQUIRED"
    second = execute_plan(db, company_id=company.id, workflow_id=workflow.id, actor_id=user.id)
    assert len(second) == 7
    assert len(db.execute(select(AgentTaskAttempt).where(AgentTaskAttempt.company_id == company.id)).scalars().all()) == 7
    assert db.execute(select(AccountingWorkflow).where(AccountingWorkflow.company_id == company.id,
        AccountingWorkflow.id == workflow.id)).scalar_one().status == "NEEDS_REVIEW"


def test_agent_task_listing_is_tenant_scoped(db):
    from app.core.exceptions import NotFoundError
    user, company, _, workflow = _workflow(db, "agents-tenant-a", 72)
    other, other_company, _, _ = _workflow(db, "agents-tenant-b", 73)
    execute_plan(db, company_id=company.id, workflow_id=workflow.id, actor_id=user.id)
    assert len(list_tasks(db, company.id, workflow.id)) == 7
    try:
        list_tasks(db, other_company.id, workflow.id)
        assert False, "cross-company workflow access should fail"
    except NotFoundError:
        pass


