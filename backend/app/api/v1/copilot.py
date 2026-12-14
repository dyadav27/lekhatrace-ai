"""Authenticated company-scoped accounting copilot conversations."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import TenantContext, get_tenant_context
from app.schemas.copilot import CopilotConversationCreate, CopilotMessageCreate
from app.services import accounting_copilot as copilot

router = APIRouter()


@router.get("/capabilities")
def capabilities(ctx: TenantContext = Depends(get_tenant_context)):
    return copilot.capability_metadata()


@router.post("/conversations")
def create_conversation(payload: CopilotConversationCreate,
                        ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return copilot.create_conversation(db, company_id=ctx.company_id, user_id=ctx.user.id, title=payload.title)


@router.get("/conversations")
def list_conversations(offset: int = Query(default=0, ge=0), limit: int = Query(default=30, ge=1, le=50),
                       ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return copilot.list_conversations(db, company_id=ctx.company_id, user_id=ctx.user.id, offset=offset, limit=limit)


@router.get("/conversations/{conversation_id}")
def conversation_history(conversation_id: str, offset: int = Query(default=0, ge=0),
                         limit: int = Query(default=50, ge=1, le=100),
                         ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return copilot.conversation_history(db, company_id=ctx.company_id, user_id=ctx.user.id,
        conversation_id=conversation_id, offset=offset, limit=limit)


@router.post("/conversations/{conversation_id}/messages")
def submit_message(conversation_id: str, payload: CopilotMessageCreate,
                   ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return copilot.submit_message(db, company_id=ctx.company_id, user_id=ctx.user.id,
        conversation_id=conversation_id, content=payload.content, client_message_id=payload.client_message_id)


@router.get("/conversations/{conversation_id}/tool-executions")
def tool_history(conversation_id: str, offset: int = Query(default=0, ge=0),
                 limit: int = Query(default=50, ge=1, le=100),
                 ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return copilot.tool_history(db, company_id=ctx.company_id, user_id=ctx.user.id,
        conversation_id=conversation_id, offset=offset, limit=limit)


@router.post("/conversations/{conversation_id}/archive")
def archive_conversation(conversation_id: str, ctx: TenantContext = Depends(get_tenant_context),
                         db: Session = Depends(get_db)):
    return copilot.archive_conversation(db, company_id=ctx.company_id, user_id=ctx.user.id,
        conversation_id=conversation_id)
