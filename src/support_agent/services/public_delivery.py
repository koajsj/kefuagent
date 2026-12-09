"""Narrow anonymous delivery capabilities; never a management identity."""

import hashlib
import hmac
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4, uuid5

from sqlalchemy import func, select

from support_agent.db import set_tenant
from support_agent.dependencies import locked_staff_context
from support_agent.errors import AppError, missing
from support_agent.models import (
    AgentConfig,
    Conversation,
    Membership,
    Message,
    ModelCall,
    Publication,
    PublicRoute,
    Tenant,
    ToolExecution,
    User,
    VisitorSession,
)
from support_agent.public_schemas import VisitorMessageReceipt
from support_agent.security import token_digest
from support_agent.services import agent_turns, conversations, tool_execution
from support_agent.services.audit import record
from support_agent.services.resources import get_owned, reject_source_contention
from support_agent.services.tool_connectors import PUBLIC_DENIED_KEYS
from support_agent.tool_protocol import AgentTurnInput, ExecutionContext


def validate_public_tools(db, context, config, tool_ids, request):
    tools = tool_execution.authorized_tools(
        db, replace(context, role="visitor"), config.id, request.app.state.tool_registry
    )
    # This is publication configuration, before a visitor session exists. Apply
    # the same static exclusions as runtime rather than relying on session context.
    allowed = {str(t.id) for t in tools if t.key not in PUBLIC_DENIED_KEYS}
    if not set(map(str, tool_ids)).issubset(allowed):
        raise AppError(
            422, "public_tool_denied", "Public tools require active low-risk read-only Agent grants"
        )


def create(db, context, data, request):
    context = locked_staff_context(db, context, request, admin=True)
    config = get_owned(db, AgentConfig, context, data.agent_config_id, lock=True)
    validate_public_tools(db, context, config, data.public_tool_ids, request)
    route = PublicRoute(tenant_id=context.tenant_id)
    db.add(route)
    db.flush()
    row = Publication(
        id=route.id,
        tenant_id=context.tenant_id,
        agent_config_id=config.id,
        created_by=context.user_id,
        name=data.name,
        agent_version=config.version,
        public_tool_ids=[str(t) for t in data.public_tool_ids],
    )
    db.add(row)
    db.flush()
    record(db, request, "publication.create", "publication", row.id, tenant_id=context.tenant_id)
    return row


def change(db, context, pid, data, request):
    context = locked_staff_context(db, context, request, admin=True)
    row = get_owned(db, Publication, context, pid, lock=True)
    config = get_owned(db, AgentConfig, context, row.agent_config_id, lock=True)
    if row.revoked_at:
        raise AppError(409, "publication_revoked", "Create a new public entry")
    if row.version != data.expected_version:
        raise AppError(409, "version_conflict", "Reload publication before changing it")
    if data.enabled and not config.enabled:
        raise AppError(409, "agent_disabled", "Enable the Agent first")
    if data.enabled:
        validate_public_tools(db, context, config, row.public_tool_ids, request)
    row.enabled = data.enabled
    if data.enabled:
        row.created_by = context.user_id
    row.agent_version = config.version
    row.version += 1
    record(
        db,
        request,
        "publication.publish" if row.enabled else "publication.offline",
        "publication",
        row.id,
        tenant_id=context.tenant_id,
    )
    db.flush()
    return row


def revoke(db, context, pid, request):
    context = locked_staff_context(db, context, request, admin=True)
    row = get_owned(db, Publication, context, pid, lock=True)
    row.enabled = False
    row.revoked_at = datetime.now(UTC)
    row.version += 1
    record(db, request, "publication.revoke", "publication", pid, tenant_id=context.tenant_id)


def locate(db, pid, request, *, nowait=False, lock_config=False):
    route = db.get(PublicRoute, pid)
    if route is None:
        raise missing()
    set_tenant(db, route.tenant_id)
    request.state.tenant_id = route.tenant_id
    row = db.scalar(
        select(Publication)
        .where(Publication.id == pid, Publication.tenant_id == route.tenant_id)
        .with_for_update(read=True, nowait=nowait)
        .execution_options(populate_existing=True)
    )
    if not row or not row.enabled or row.revoked_at:
        raise missing()
    owner = db.scalar(
        select(User)
        .where(User.id == row.created_by)
        .with_for_update(read=True, nowait=nowait)
        .execution_options(populate_existing=True)
    )
    tenant = db.scalar(
        select(Tenant)
        .where(Tenant.id == row.tenant_id)
        .with_for_update(read=True, nowait=nowait)
        .execution_options(populate_existing=True)
    )
    link = db.scalar(
        select(Membership)
        .where(
            Membership.tenant_id == row.tenant_id,
            Membership.user_id == row.created_by,
            Membership.status == "active",
            Membership.role == "admin",
        )
        .with_for_update(read=True, nowait=nowait)
        .execution_options(populate_existing=True)
    )
    config = db.get(
        AgentConfig,
        row.agent_config_id,
        populate_existing=True,
        with_for_update={"read": True, "nowait": nowait} if lock_config else None,
    )
    if (
        not config
        or not config.enabled
        or config.version != row.agent_version
        or not owner
        or owner.status != "active"
        or not tenant
        or tenant.status != "active"
        or not link
    ):
        raise missing()
    return row, config, link


def start(db, pid, request, *, bootstrap_token):
    from support_agent.services.widget_identity import (
        consume,
        credential_scope,
        lock_issuance,
        signed_credential,
    )

    with reject_source_contention():
        row, _, _ = locate(db, pid, request, nowait=True)
    lock_issuance(db, "visitor-start", row.tenant_id)
    # No raw IP or forwarded headers are retained.
    now = datetime.now(UTC)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    ip = request.client.host if request.client else "unknown"
    rate_key = request.app.state.settings.public_rate_key
    if rate_key is None:
        raise AppError(
            503,
            "public_rate_key_unavailable",
            "Configure a private PUBLIC_RATE_KEY before accepting anonymous sessions",
        )
    iphash = hmac.new(
        rate_key.get_secret_value().encode(), (str(pid) + ":" + ip).encode(), hashlib.sha256
    ).hexdigest()
    total = db.scalar(
        select(func.count())
        .select_from(VisitorSession)
        .where(VisitorSession.tenant_id == row.tenant_id, VisitorSession.created_at >= day)
    )
    recent, daily = db.execute(
        select(
            func.count().filter(VisitorSession.created_at >= now - timedelta(minutes=1)),
            func.count().filter(VisitorSession.created_at >= day),
        ).where(
            VisitorSession.tenant_id == row.tenant_id,
            VisitorSession.publication_id == pid,
            VisitorSession.ip_hash == iphash,
            VisitorSession.created_at >= min(day, now - timedelta(minutes=1)),
        )
    ).one()
    if total >= 1000 or recent >= 3 or daily >= 20:
        raise AppError(
            429, "visitor_limit_exceeded", "Public session creation limit reached; retry later"
        )
    with reject_source_contention():
        # Lock the published Agent after the rate gate, before consuming the grant.
        row, _, _ = locate(db, pid, request, nowait=True, lock_config=True)
        site, grant_expires_at = consume(db, row, bootstrap_token, request)
    conv = Conversation(
        tenant_id=row.tenant_id,
        created_by=row.created_by,
        subject=row.name + " · 访客",
        channel="public",
    )
    db.add(conv)
    db.flush()
    visitor_id = uuid4()
    expires_at = min(datetime.now(UTC) + timedelta(hours=1), site.verification_expires_at)
    token = signed_credential(
        request.app.state.settings,
        "visitor",
        credential_scope(row, site, visitor_id, expires_at, conversation_id=conv.id),
    )
    visitor = VisitorSession(
        id=visitor_id,
        tenant_id=row.tenant_id,
        publication_id=pid,
        publication_version=row.version,
        conversation_id=conv.id,
        site_id=site.id,
        site_version=site.version,
        token_hash=token_digest(token),
        ip_hash=iphash,
        expires_at=expires_at,
    )
    db.add(visitor)
    request.state.visitor_session_id = visitor.id
    record(db, request, "visitor.start", "visitor_session", visitor.id, tenant_id=row.tenant_id)
    db.flush()
    if grant_expires_at <= datetime.now(UTC):
        raise AppError(401, "widget_bootstrap_invalid", "Bootstrap expired during session creation")
    check_visitor_expiry(expires_at)
    return {"id": visitor.id, "token": token, "expires_at": visitor.expires_at}


def check_visitor_expiry(expires_at):
    if expires_at <= datetime.now(UTC):
        raise AppError(401, "visitor_authentication_required", "Visitor session expired or invalid")


def authenticate(db, pid, sid, request, *, nowait=False):
    return _authenticate(db, pid, sid, request, nowait=nowait, allow_ended=False)


def _authenticate(db, pid, sid, request, *, nowait, allow_ended):
    row, _, link = locate(db, pid, request, nowait=nowait)
    authorization = request.headers.get("authorization", "")
    if not authorization.startswith("Visitor ") or not 20 <= len(authorization[8:]) <= 256:
        raise AppError(
            401, "visitor_authentication_required", "A valid visitor session is required"
        )
    digest = token_digest(authorization[8:])
    visitor = db.scalar(
        select(VisitorSession)
        .where(
            VisitorSession.tenant_id == row.tenant_id,
            VisitorSession.id == sid,
            VisitorSession.publication_id == pid,
            VisitorSession.token_hash == digest,
        )
        .execution_options(populate_existing=True)
    )
    if (
        not visitor
        or (visitor.ended_at is not None and not allow_ended)
        or visitor.expires_at <= datetime.now(UTC)
        or visitor.publication_version != row.version
    ):
        raise AppError(401, "visitor_authentication_required", "Visitor session expired or invalid")
    from support_agent.services.widget_identity import authenticate_site

    site = authenticate_site(db, visitor, request, nowait=nowait)
    from support_agent.services.widget_identity import credential_scope, verify_credential

    if not verify_credential(
        request.app.state.settings,
        "visitor",
        credential_scope(
            row, site, visitor.id, visitor.expires_at, conversation_id=visitor.conversation_id
        ),
        authorization[8:],
    ):
        raise AppError(
            401,
            "visitor_authentication_required",
            "Visitor credential signature is no longer valid",
        )
    authorized_until = min(visitor.expires_at, site.verification_expires_at)
    check_visitor_expiry(authorized_until)
    request.state.visitor_session_id = visitor.id
    request.state.visitor_digest = digest
    request.state.publication_id = pid
    request.state.visitor_authorized_until = authorized_until
    # A delegated owner is retained for existing foreign keys, while audit actor remains anonymous.
    return ExecutionContext(
        tenant_id=row.tenant_id,
        user_id=row.created_by,
        membership_id=link.id,
        role="visitor",
        request_id=request.state.request_id,
        public_session_id=visitor.id,
        conversation_id=visitor.conversation_id,
        agent_config_id=row.agent_config_id,
    )


def lifecycle_review(db, pid, sid, request):
    with reject_source_contention():
        context = _authenticate(db, pid, sid, request, nowait=True, allow_ended=True)
        get_owned(db, Conversation, context, context.conversation_id, read_lock=True, nowait=True)
        visitor = get_owned(db, VisitorSession, context, sid, read_lock=True, nowait=True)
        get_owned(db, AgentConfig, context, context.agent_config_id, read_lock=True, nowait=True)
        current = _authenticate(db, pid, sid, request, nowait=True, allow_ended=True)
        if (current.tenant_id, current.conversation_id, current.agent_config_id) != (
            context.tenant_id,
            context.conversation_id,
            context.agent_config_id,
        ):
            raise AppError(403, "visitor_access_revoked", "Public delivery is no longer authorized")
        yield {"status": "ended" if visitor.ended_at is not None else "active"}
        _authenticate(db, pid, sid, request, nowait=True, allow_ended=True)


def resume_visitor(db, context, request, *, nowait=False):
    with reject_source_contention():
        current = authenticate(
            db, request.state.publication_id, context.public_session_id, request, nowait=nowait
        )
    if (
        current.tenant_id != context.tenant_id
        or current.conversation_id != context.conversation_id
        or current.agent_config_id != context.agent_config_id
    ):
        raise AppError(403, "visitor_access_revoked", "Public delivery is no longer authorized")
    return current


def public_tool_allowed(db, context, tool_id):
    visitor = db.get(VisitorSession, context.public_session_id, populate_existing=True)
    publication = (
        db.get(Publication, visitor.publication_id, populate_existing=True) if visitor else None
    )
    return bool(
        publication
        and publication.enabled
        and not publication.revoked_at
        and publication.version == visitor.publication_version
        and str(tool_id) in publication.public_tool_ids
    )


def turn(db, context, data, request, *, call_id_only=False):
    with reject_source_contention():
        conversation = get_owned(
            db, Conversation, context, context.conversation_id, lock=True, nowait=True
        )
        context = delivery_guard(db, context, request, nowait=True)
    # Share the conversation lock with handling changes and AI reservations. A durable,
    # session-scoped message ID prevents retries from becoming AI turns after a mode switch.
    message_id = uuid5(context.public_session_id, "visitor-message:" + str(data.idempotency_key))
    message = db.scalar(
        select(Message).where(
            Message.tenant_id == context.tenant_id,
            Message.conversation_id == conversation.id,
            Message.id == message_id,
        )
    )
    if message:
        receipt = message_receipt(db, context, message.id, request)
        if message.content != data.content:
            raise AppError(409, "idempotency_conflict", "Key is associated with another input")
        return receipt
    if conversation.support_state in {"waiting", "human"}:
        previous_call = db.scalar(
            select(ModelCall.id).where(
                ModelCall.tenant_id == context.tenant_id,
                ModelCall.conversation_id == conversation.id,
                ModelCall.idempotency_key == data.idempotency_key,
            )
        )
        if previous_call is None:
            return _append_visitor_message(db, context, conversation, data, request)
    return agent_turns.turn(
        db,
        context,
        conversation.id,
        AgentTurnInput(
            agent_config_id=context.agent_config_id,
            content=data.content,
            idempotency_key=data.idempotency_key,
        ),
        request,
        call_id_only=call_id_only,
    )


def visitor_message(db, context, data, request):
    with reject_source_contention():
        conversation = get_owned(
            db, Conversation, context, context.conversation_id, lock=True, nowait=True
        )
        context = delivery_guard(db, context, request, nowait=True)
    return _append_visitor_message(db, context, conversation, data, request)


def _append_visitor_message(db, context, conversation, data, request):
    message_id = uuid5(context.public_session_id, "visitor-message:" + str(data.idempotency_key))
    message = db.scalar(select(Message).where(Message.id == message_id))
    if message:
        receipt = message_receipt(db, context, message.id, request)
        if message.content != data.content:
            raise AppError(409, "idempotency_conflict", "Key is associated with another input")
        return receipt
    previous_call = db.scalar(
        select(ModelCall.id).where(
            ModelCall.tenant_id == context.tenant_id,
            ModelCall.conversation_id == conversation.id,
            ModelCall.idempotency_key == data.idempotency_key,
        )
    )
    if previous_call is not None:
        raise AppError(409, "idempotency_conflict", "Key is associated with an AI turn")
    if conversation.status != "open" or conversation.support_state == "resolved":
        raise AppError(409, "conversation_closed", "Conversation is closed")
    if conversation.support_state not in {"waiting", "human"}:
        raise AppError(409, "human_handling_required", "Conversation is not awaiting human support")
    since = datetime.now(UTC) - timedelta(minutes=1)
    recent = db.scalar(
        select(func.count())
        .select_from(Message)
        .where(
            Message.tenant_id == context.tenant_id,
            Message.conversation_id == conversation.id,
            Message.role == "user",
            Message.source == "manual",
            Message.created_at >= since,
        )
    )
    if recent >= 30:
        raise AppError(
            429, "visitor_message_limit_exceeded", "Message rate limit reached; retry later"
        )
    message = Message(
        id=message_id,
        tenant_id=context.tenant_id,
        conversation_id=conversation.id,
        created_by=context.user_id,
        role="user",
        source="manual",
        content=data.content,
        created_at=func.clock_timestamp(),
        message_metadata={"visitor_session_id": str(context.public_session_id)},
    )
    db.add(message)
    conversation.updated_at = datetime.now(UTC)
    db.flush()
    record(db, request, "visitor.message", "message", message.id, tenant_id=context.tenant_id)
    return message_receipt(db, context, message.id, request)


def message_receipt(db, context, message_id, request):
    message = get_owned(db, Message, context, message_id)
    if (
        message.conversation_id != context.conversation_id
        or message.source != "manual"
        or message.role != "user"
        or message.message_metadata.get("visitor_session_id") != str(context.public_session_id)
    ):
        raise missing()
    receipt = VisitorMessageReceipt(
        conversation_id=message.conversation_id,
        message_id=message.id,
        request_id=request.state.request_id,
    )
    with reject_source_contention():
        resume_visitor(db, context, request, nowait=True)
    return receipt


def delivery_guard(db, context, request, *, nowait=False):
    # Owner/tenant/member locks are acquired by authenticate before conversation/config.
    # Never carry these locks across provider/tool I/O: all callers commit before transport.
    get_owned(db, Conversation, context, context.conversation_id, read_lock=True, nowait=nowait)
    get_owned(db, VisitorSession, context, context.public_session_id, read_lock=True, nowait=nowait)
    get_owned(db, AgentConfig, context, context.agent_config_id, read_lock=True, nowait=nowait)
    return resume_visitor(db, context, request, nowait=nowait)


def history(db, context, request, limit, offset, *, after=None, before=None, message_ids=None):
    with reject_source_contention():
        context = delivery_guard(db, context, request, nowait=True)
    rows, _ = conversations.history(
        db,
        context,
        context.conversation_id,
        limit,
        offset,
        request,
        True,
        after=after,
        before=before,
        message_ids=message_ids,
    )
    call_ids = {
        row.model_call_id
        for row in rows
        if row.role == "assistant"
        and row.model_call_id
        and not (row.message_metadata if hasattr(row, "message_metadata") else row.metadata).get(
            "redacted"
        )
        and (
            row.source == "manual"
            or (row.message_metadata if hasattr(row, "message_metadata") else row.metadata).get(
                "final"
            )
        )
    }
    calls = {}
    executions_by_call = {}
    if call_ids:
        calls = {
            call.id: call
            for call in db.scalars(
                select(ModelCall).where(
                    ModelCall.tenant_id == context.tenant_id,
                    ModelCall.conversation_id == context.conversation_id,
                    ModelCall.id.in_(call_ids),
                )
            )
        }
        for execution in db.scalars(
            select(ToolExecution)
            .where(
                ToolExecution.tenant_id == context.tenant_id,
                ToolExecution.model_call_id.in_(call_ids),
            )
            .order_by(ToolExecution.created_at, ToolExecution.id)
        ):
            executions_by_call.setdefault(execution.model_call_id, []).append(execution)
    result = []
    for row in rows:
        metadata = row.message_metadata if hasattr(row, "message_metadata") else row.metadata
        if row.role not in {"user", "assistant"} or (
            row.role == "assistant"
            and row.source != "manual"
            and not metadata.get("final")
            and not metadata.get("redacted")
        ):
            continue
        content = row.content
        tools = []
        if row.role == "assistant" and row.model_call_id and not metadata.get("redacted"):
            call = calls.get(row.model_call_id)
            with reject_source_contention():
                try:
                    if call is None:
                        raise missing()
                    executions = executions_by_call.get(call.id, [])
                    tool_execution.ensure_delivery(
                        db, context, call, executions, request, nowait=True
                    )
                    tools = [
                        {
                            "name": e.tool_name,
                            "status": e.status,
                            "data": e.result,
                            "error_category": e.error_category,
                        }
                        for e in executions
                    ]
                except AppError:
                    content, metadata = "[知识或工具结果交付权限已失效]", {}
        result.append(
            {
                "id": row.id,
                "role": row.role,
                "source": row.source,
                "content": content,
                "created_at": row.created_at,
                "citations": metadata.get("citations", []),
                "tool_results": tools,
            }
        )
    return result


def describe(db, context, row):
    config = get_owned(db, AgentConfig, context, row.agent_config_id)
    owner = db.get(User, row.created_by)
    membership = db.scalar(
        select(Membership).where(
            Membership.tenant_id == context.tenant_id,
            Membership.user_id == row.created_by,
            Membership.role == "admin",
            Membership.status == "active",
        )
    )
    return {
        field: getattr(row, field)
        for field in (
            "id",
            "agent_config_id",
            "name",
            "enabled",
            "version",
            "agent_version",
            "public_tool_ids",
            "revoked_at",
            "created_at",
        )
    } | {
        "requires_republish": config.version != row.agent_version,
        "available": bool(
            row.enabled
            and not row.revoked_at
            and config.enabled
            and config.version == row.agent_version
            and owner
            and owner.status == "active"
            and membership
        ),
    }


def end(db, context, request):
    from support_agent.services.chat import expire_active_calls

    with reject_source_contention():
        conv = get_owned(db, Conversation, context, context.conversation_id, lock=True, nowait=True)
        visitor = get_owned(
            db, VisitorSession, context, context.public_session_id, lock=True, nowait=True
        )
        context = delivery_guard(db, context, request, nowait=True)
        expire_active_calls(db, context, conv.id, request, nowait=True)
        visitor.ended_at = datetime.now(UTC)
        conv.status = "closed"
        conv.support_state = "resolved"
        conv.resolved_at = datetime.now(UTC)
        conv.version += 1
        record(
            db, request, "visitor.end", "visitor_session", visitor.id, tenant_id=context.tenant_id
        )
        db.flush()
        check_visitor_expiry(request.state.visitor_authorized_until)
