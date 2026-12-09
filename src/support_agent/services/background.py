"""Shared durable-worker identity and model admission; no permanent service-user bypass."""

from datetime import UTC, datetime, timedelta
from enum import StrEnum
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import null, select
from starlette.requests import Request

from support_agent.dependencies import locked_staff_context
from support_agent.errors import AppError
from support_agent.models import AgentConfig, Membership, ModelCall
from support_agent.schemas import RuntimeConfig
from support_agent.services import knowledge_provenance, limits
from support_agent.services.audit import record
from support_agent.services.resources import get_owned
from support_agent.tool_protocol import ExecutionContext


class BatchResult(StrEnum):
    IDLE = "idle"
    PROCESSED = "processed"
    FAILED = "failed"


def request_for(state, job=None):
    request = Request(
        {
            "type": "http",
            "method": "WORKER",
            "path": "/worker",
            "headers": [],
            "app": SimpleNamespace(state=state),
        }
    )
    request.state.request_id = uuid4()
    if job is not None:
        request.state.actor_id = job.requested_by
        request.state.session_id = job.auth_session_id
    return request


def identity(db, job, request, *, admin=False):
    membership = db.scalar(
        select(Membership).where(
            Membership.tenant_id == job.tenant_id, Membership.user_id == job.requested_by
        )
    )
    context = ExecutionContext(
        tenant_id=job.tenant_id,
        user_id=job.requested_by,
        membership_id=membership.id if membership else None,
        role=membership.role if membership else "",
        request_id=request.state.request_id,
    )
    return locked_staff_context(db, context, request, admin=admin)


def model_call(db, context, aid, request, *, kind, conversation_id=None):
    if conversation_id is not None:
        from support_agent.services.chat import expire_active_calls

        expire_active_calls(db, context, conversation_id, request)
    config = get_owned(db, AgentConfig, context, aid, lock=True)
    call = ModelCall(
        tenant_id=context.tenant_id,
        created_by=context.user_id,
        conversation_id=conversation_id,
        agent_config_id=config.id,
        config_version=config.version,
        model=config.model,
        kind=kind,
        status="running",
        attempts=null(),
        request_id=request.state.request_id,
        lease_expires_at=datetime.now(UTC) + timedelta(seconds=240),
        result={},
        steps=[],
    )
    db.add(call)
    knowledge_provenance.initialize(call)
    db.flush()
    limits.admit(
        db,
        context,
        call,
        request,
        RuntimeConfig.model_validate(config.runtime).model_dump(),
        offline=config.provider == "demo",
    )
    record(db, request, "model_call.start", "model_call", call.id, tenant_id=context.tenant_id)
    return call


def active_call(db, context, call_id):
    call = get_owned(db, ModelCall, context, call_id, lock=True)
    if call.status != "running" or call.lease_expires_at <= datetime.now(UTC):
        raise AppError(409, "execution_interrupted", "Model call is no longer active")
    return call


def fail_call(db, context, call_id, request, *, error):
    call = db.scalar(
        select(ModelCall)
        .where(ModelCall.tenant_id == context.tenant_id, ModelCall.id == call_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if call is not None and call.status == "running":
        finish(db, call, request, error=error)


def recover_expired(db, tid, state):
    # Recover orphaned worker calls even if no operator opens their history.
    # These call kinds have no tool execution to reconcile. Skip locks held by
    # API reconciliation rather than waiting while this batch holds other calls.
    calls = db.scalars(
        select(ModelCall)
        .where(
            ModelCall.tenant_id == tid,
            ModelCall.kind.in_(["draft", "embedding", "search"]),
            ModelCall.status == "running",
            ModelCall.lease_expires_at <= datetime.now(UTC),
        )
        .order_by(ModelCall.lease_expires_at, ModelCall.id)
        .with_for_update(skip_locked=True)
        .limit(32)
    ).all()
    if not calls:
        return BatchResult.IDLE
    request = request_for(state)
    for call in calls:
        # Leave individual step and ledger reservations intact. A late result
        # can settle its own attempt, but cannot reopen the call or publish.
        finish(db, call, request, error="interrupted_result_unknown")
    db.commit()
    return BatchResult.FAILED


def finish(db, call, request, *, error=None):
    call.status = "failed" if error else "answered"
    call.phase = "failed" if error else "complete"
    call.error_category = error
    limits.settle(call)

    record(
        db,
        request,
        "model_call.finish",
        "model_call",
        call.id,
        tenant_id=call.tenant_id,
        outcome="failure" if error else "success",
        reason=error,
    )
