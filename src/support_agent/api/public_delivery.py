from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from support_agent.dependencies import Database, TenantAdmin
from support_agent.models import Conversation, Publication, VisitorFeedback
from support_agent.operations_schemas import FeedbackInput, FeedbackOut
from support_agent.public_schemas import (
    PublicationCreate,
    PublicationOut,
    PublicationPatch,
    PublicInfo,
    PublicMessage,
    PublicRun,
    VisitorLifecycle,
    VisitorMessageReceipt,
    VisitorOut,
    VisitorTurn,
)
from support_agent.security_schemas import BootstrapInput, BootstrapOut, VisitorStart
from support_agent.services import public_delivery as delivery
from support_agent.services.audit import record
from support_agent.services.resources import get_owned, list_owned, reject_source_contention
from support_agent.tool_protocol import AgentTurnOut

router = APIRouter(tags=["Public delivery"])


@router.post("/publications", response_model=PublicationOut, status_code=201)
def create(data: PublicationCreate, request: Request, db: Database, context: TenantAdmin):
    return delivery.describe(db, context, delivery.create(db, context, data, request))


@router.get("/publications", response_model=list[PublicationOut])
def publications(
    db: Database,
    context: TenantAdmin,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    return [
        delivery.describe(db, context, row)
        for row in list_owned(db, Publication, context, limit, offset)
    ]


@router.patch("/publications/{pid}", response_model=PublicationOut)
def change(pid: UUID, data: PublicationPatch, request: Request, db: Database, context: TenantAdmin):
    return delivery.describe(db, context, delivery.change(db, context, pid, data, request))


@router.delete("/publications/{pid}", status_code=204)
def revoke(pid: UUID, request: Request, db: Database, context: TenantAdmin):
    delivery.revoke(db, context, pid, request)


@router.get("/public/{pid}", response_model=PublicInfo)
def info(pid: UUID, request: Request, db: Database):
    row, config, _ = delivery.locate(db, pid, request)
    return {
        "id": row.id,
        "name": row.name,
        "mode": "demo" if config.provider == "demo" else "model",
        "version": row.version,
    }


@router.post("/public/{pid}/sessions", response_model=VisitorOut, status_code=201)
def start(pid: UUID, data: VisitorStart, request: Request, db: Database):
    return delivery.start(db, pid, request, bootstrap_token=data.bootstrap_token)


@router.post("/public/{pid}/bootstrap", response_model=BootstrapOut)
def widget_bootstrap(pid: UUID, data: BootstrapInput, request: Request, db: Database):
    from support_agent.services.widget_identity import bootstrap

    return bootstrap(db, pid, data, request)


def visitor(pid: UUID, sid: UUID, request: Request, db: Database):
    with reject_source_contention():
        return delivery.authenticate(db, pid, sid, request, nowait=True)


Visitor = Annotated[object, Depends(visitor)]


def reviewed_visitor(request: Request, db: Database, context: Visitor):
    with reject_source_contention():
        current = delivery.delivery_guard(db, context, request, nowait=True)
        yield current
        # Function-scoped teardown runs after the response model is serialized.
        delivery.resume_visitor(db, current, request, nowait=True)


ReviewedVisitor = Annotated[object, Depends(reviewed_visitor, scope="function")]


def feedback_writer(request: Request, db: Database, context: Visitor):
    with reject_source_contention():
        # Take the write lock first. Export review also locks the conversation
        # to protect its feedback set, even before the first rating exists.
        get_owned(db, Conversation, context, context.conversation_id, lock=True, nowait=True)
    yield from reviewed_visitor(request, db, context)


FeedbackWriter = Annotated[object, Depends(feedback_writer, scope="function")]


def lifecycle_context(pid: UUID, sid: UUID, request: Request, db: Database):
    yield from delivery.lifecycle_review(db, pid, sid, request)


LifecycleContext = Annotated[dict, Depends(lifecycle_context, scope="function")]


@router.get("/public/{pid}/sessions/{sid}/lifecycle", response_model=VisitorLifecycle)
def lifecycle(context: LifecycleContext):
    return context


@router.post(
    "/public/{pid}/sessions/{sid}/turns", response_model=AgentTurnOut | VisitorMessageReceipt
)
def turn(data: VisitorTurn, request: Request, db: Database, context: Visitor):
    return delivery.turn(db, context, data, request)


@router.post("/public/{pid}/sessions/{sid}/messages", response_model=VisitorMessageReceipt)
def send_message(data: VisitorTurn, request: Request, db: Database, context: Visitor):
    return delivery.visitor_message(db, context, data, request)


@router.get("/public/{pid}/sessions/{sid}/messages", response_model=list[PublicMessage])
def history(
    request: Request,
    response: Response,
    db: Database,
    context: Visitor,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    after: UUID | None = None,
    before: UUID | None = None,
    message_ids: list[UUID] | None = Query(None, alias="id", min_length=1, max_length=100),
):
    rows = delivery.history(
        db, context, request, limit, offset, after=after, before=before, message_ids=message_ids
    )
    conversation = get_owned(db, Conversation, context, context.conversation_id)
    response.headers["X-Conversation-Status"] = conversation.status
    response.headers["X-Support-State"] = conversation.support_state
    response.headers["X-Conversation-Version"] = str(conversation.version)
    with reject_source_contention():
        delivery.resume_visitor(db, context, request, nowait=True)
    return rows


@router.post("/public/{pid}/sessions/{sid}/end", status_code=204)
def end(request: Request, db: Database, context: Visitor):
    delivery.end(db, context, request)


@router.get("/public/{pid}/sessions/{sid}/status", response_model=PublicRun | None)
def status(request: Request, db: Database, context: ReviewedVisitor):
    from support_agent.models import ModelCall
    from support_agent.services.chat import reconcile_expired

    row = db.scalar(
        select(ModelCall)
        .where(
            ModelCall.tenant_id == context.tenant_id,
            ModelCall.conversation_id == context.conversation_id,
            ModelCall.visitor_session_id == context.public_session_id,
        )
        .order_by(ModelCall.created_at.desc(), ModelCall.id.desc())
        .limit(1)
    )
    if row is None:
        return None
    return reconcile_expired(db, context, [row], request, nowait=True)[0]


@router.post(
    "/public/{pid}/sessions/{sid}/turns/stream",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "SSE stage/delta/completed/pending/failed/timed_out; 200 is not a success outcome",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        }
    },
)
def stream_turn(data: VisitorTurn, request: Request, db: Database, context: Visitor):
    from support_agent.streaming import response

    return response(request, context, context.conversation_id, data, public=True)


@router.get("/public/{pid}/sessions/{sid}/feedback", response_model=FeedbackOut | None)
def feedback(db: Database, context: ReviewedVisitor):
    return db.scalar(
        select(VisitorFeedback).where(
            VisitorFeedback.tenant_id == context.tenant_id,
            VisitorFeedback.visitor_session_id == context.public_session_id,
        )
    )


@router.post("/public/{pid}/sessions/{sid}/feedback", response_model=FeedbackOut)
def rate(data: FeedbackInput, db: Database, request: Request, context: FeedbackWriter):
    row = db.scalar(
        select(VisitorFeedback).where(
            VisitorFeedback.tenant_id == context.tenant_id,
            VisitorFeedback.visitor_session_id == context.public_session_id,
        )
    )
    if row is None:
        row = VisitorFeedback(
            tenant_id=context.tenant_id,
            conversation_id=context.conversation_id,
            visitor_session_id=context.public_session_id,
        )
        db.add(row)
    row.rating = data.rating
    row.comment = data.comment or ""
    db.flush()
    record(
        db,
        request,
        "visitor.feedback",
        "visitor_session",
        context.public_session_id,
        tenant_id=context.tenant_id,
        details={"rating": row.rating},
    )
    return row
