"""Staff-only, opt-in quotations with immutable provenance and non-restorable tombstones.

Customer facts never come from model output and are not automatically sent to models.
Forgetting clears this copy; it does not claim to erase the source conversation or backups.
"""

from datetime import UTC, datetime, timedelta
from hashlib import sha256

from sqlalchemy import String, and_, cast, func, or_, select, update

from support_agent.dependencies import locked_staff_context, resume_context
from support_agent.desk_schemas import CustomerMemoryOut
from support_agent.errors import AppError, forbidden
from support_agent.models import (
    Conversation,
    ConversationCustomer,
    Customer,
    CustomerMemory,
    Message,
    ModelCall,
    VisitorSession,
)
from support_agent.services import operations
from support_agent.services.audit import record
from support_agent.services.resources import get_owned, reject_source_contention


def visitor_source(message_id, conversation_id, tenant_id):
    """Only public visitor input has a server-recorded visitor provenance."""
    return (
        select(Message.id)
        .join(
            Conversation,
            and_(
                Conversation.tenant_id == Message.tenant_id,
                Conversation.id == Message.conversation_id,
            ),
        )
        .join(
            VisitorSession,
            and_(
                VisitorSession.tenant_id == Message.tenant_id,
                VisitorSession.conversation_id == Message.conversation_id,
            ),
        )
        .outerjoin(
            ModelCall,
            and_(
                ModelCall.tenant_id == Message.tenant_id,
                ModelCall.conversation_id == Message.conversation_id,
                ModelCall.id == Message.model_call_id,
            ),
        )
        .where(
            Message.id == message_id,
            Message.conversation_id == conversation_id,
            Message.tenant_id == tenant_id,
            Message.role == "user",
            Conversation.channel == "public",
            or_(
                and_(
                    Message.source == "manual",
                    Message.message_metadata["visitor_session_id"].as_string()
                    == cast(VisitorSession.id, String),
                ),
                and_(Message.source == "agent", ModelCall.visitor_session_id == VisitorSession.id),
            ),
        )
        .correlate_except(Message, Conversation, VisitorSession, ModelCall)
        .exists()
    )


def listing(db, context, cid, limit, offset, request):
    context = locked_staff_context(db, context, request)
    with reject_source_contention():
        customer = get_owned(db, Customer, context, cid, read_lock=True, nowait=True)
        if not customer.memory_enabled or customer.status != "active":
            return []
        rows = db.execute(
            select(
                CustomerMemory,
                visitor_source(
                    CustomerMemory.source_message_id,
                    CustomerMemory.source_conversation_id,
                    CustomerMemory.tenant_id,
                ),
            )
            .where(
                CustomerMemory.tenant_id == context.tenant_id,
                CustomerMemory.customer_id == cid,
                CustomerMemory.deleted_at.is_(None),
                CustomerMemory.expires_at > datetime.now(UTC),
            )
            .order_by(CustomerMemory.created_at.desc(), CustomerMemory.id)
            .limit(limit)
            .offset(offset)
            .with_for_update(of=CustomerMemory, read=True, nowait=True)
            .execution_options(populate_existing=True)
        ).all()
    resume_context(db, context, request)
    now = datetime.now(UTC)
    return [
        CustomerMemoryOut.model_validate(row).model_copy(
            update={"content": row.content if verified else None, "source_verified": verified}
        )
        for row, verified in rows
        if row.expires_at > now
    ]


def consent(db, context, cid, data, request):
    context = locked_staff_context(db, context, request, admin=True)
    customer = get_owned(db, Customer, context, cid, lock=True)
    operations.check_version(customer, data.expected_version)
    customer.memory_enabled = data.enabled
    customer.version += 1
    if not data.enabled:
        db.execute(
            update(CustomerMemory)
            .where(
                CustomerMemory.tenant_id == context.tenant_id,
                CustomerMemory.customer_id == cid,
                CustomerMemory.deleted_at.is_(None),
            )
            .values(content=None, deleted_at=datetime.now(UTC), version=CustomerMemory.version + 1)
        )
    record(
        db,
        request,
        "customer_memory.consent",
        "customer",
        cid,
        tenant_id=context.tenant_id,
        details={"enabled": data.enabled, "customer_version": customer.version},
    )
    db.flush()
    return customer


def create(db, context, cid, data, request):
    context = locked_staff_context(db, context, request, admin=True)
    source = get_owned(db, Message, context, data.source_message_id)
    conversation = get_owned(db, Conversation, context, source.conversation_id, lock=True)
    customer = get_owned(db, Customer, context, cid, lock=True)
    operations.check_version(customer, data.expected_customer_version)
    linked = db.scalar(
        select(ConversationCustomer.id).where(
            ConversationCustomer.tenant_id == context.tenant_id,
            ConversationCustomer.conversation_id == conversation.id,
            ConversationCustomer.customer_id == cid,
        )
    )
    if not linked:
        raise forbidden()
    if not db.scalar(select(visitor_source(source.id, conversation.id, context.tenant_id))):
        raise AppError(
            422,
            "customer_memory_source_unverified",
            "Customer memory requires a message with recorded visitor provenance",
        )
    if not customer.memory_enabled or customer.status != "active":
        raise AppError(
            409, "customer_memory_disabled", "Enable active customer memory explicitly first"
        )
    if data.content not in source.content or not data.content.strip():
        raise AppError(
            422,
            "memory_source_mismatch",
            "Select an exact quotation from the customer's user message",
        )
    digest = sha256(data.content.encode()).hexdigest()
    existing = db.scalar(
        select(CustomerMemory).where(
            CustomerMemory.tenant_id == context.tenant_id,
            CustomerMemory.customer_id == cid,
            CustomerMemory.source_message_id == source.id,
            CustomerMemory.digest == digest,
        )
    )
    if existing:
        if existing.deleted_at or existing.expires_at <= datetime.now(UTC):
            raise AppError(
                409,
                "memory_not_restorable",
                "Forgotten or expired quotations cannot be restored from history",
            )
        return CustomerMemoryOut.model_validate(existing).model_copy(
            update={"source_verified": True}
        )
    count = db.scalar(
        select(func.count())
        .select_from(CustomerMemory)
        .where(
            CustomerMemory.tenant_id == context.tenant_id,
            CustomerMemory.customer_id == cid,
            CustomerMemory.deleted_at.is_(None),
            CustomerMemory.expires_at > func.now(),
        )
    )
    if count >= 100:
        raise AppError(
            409, "customer_memory_limit", "Forget an existing quotation before adding more"
        )
    row = CustomerMemory(
        tenant_id=context.tenant_id,
        customer_id=cid,
        source_conversation_id=source.conversation_id,
        source_message_id=source.id,
        confirmed_by=context.user_id,
        content=data.content,
        digest=digest,
        expires_at=datetime.now(UTC) + timedelta(days=data.lifetime_days),
    )
    db.add(row)
    db.flush()
    record(
        db,
        request,
        "customer_memory.confirm",
        "customer_memory",
        row.id,
        tenant_id=context.tenant_id,
        details={"customer_id": str(cid), "source_message_id": str(source.id)},
    )
    return CustomerMemoryOut.model_validate(row).model_copy(update={"source_verified": True})


def forget(db, context, cid, mid, data, request):
    context = locked_staff_context(db, context, request, admin=True)
    get_owned(db, Customer, context, cid, lock=True)
    row = get_owned(db, CustomerMemory, context, mid, lock=True)
    if row.customer_id != cid:
        raise forbidden()
    operations.check_version(row, data.expected_version)
    row.content = None
    row.deleted_at = datetime.now(UTC)
    row.version += 1
    record(
        db,
        request,
        "customer_memory.forget",
        "customer_memory",
        row.id,
        tenant_id=context.tenant_id,
        details={"customer_id": str(cid), "version": row.version},
    )
    db.flush()
    return row


def expire(db, tenant_id):
    rows = db.scalars(
        select(CustomerMemory)
        .where(
            CustomerMemory.tenant_id == tenant_id,
            CustomerMemory.deleted_at.is_(None),
            CustomerMemory.expires_at <= func.now(),
        )
        .order_by(CustomerMemory.expires_at, CustomerMemory.id)
        .limit(100)
        .with_for_update(skip_locked=True)
    ).all()
    for row in rows:
        row.content = None
        row.deleted_at = row.expires_at
        row.version += 1
    return len(rows)
