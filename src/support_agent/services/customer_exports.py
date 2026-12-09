"""Customer portability: reviewed immutable scope, snapshot ZIP and expiring private artifacts."""

import hashlib
import json
import tempfile
import time
import zipfile
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4, uuid5

from sqlalchemy import exists, func, or_, select, text

from support_agent.db import set_tenant
from support_agent.dependencies import locked_staff_context, resume_context
from support_agent.errors import AppError, forbidden
from support_agent.maintenance import confirmation
from support_agent.models import (
    AuditEvent,
    Conversation,
    ConversationAttachment,
    ConversationCustomer,
    Customer,
    CustomerExport,
    CustomerMemory,
    Message,
    Ticket,
    TicketEvent,
    VisitorFeedback,
    VisitorSession,
)
from support_agent.schemas import MessageOut
from support_agent.services import background, conversations, customer_memory
from support_agent.services.audit import record
from support_agent.services.memory import sensitive
from support_agent.services.resources import get_owned, reject_source_contention
from support_agent.storage import LocalDocumentStorage, StorageLocationChanged

POLICY = "customer_portability_v1"
PART_SIZE = 4 * 1024 * 1024
CLEANUP_BATCH = 16
ARCHIVE_LIMIT = 512 * 1024 * 1024
# These manifests need a separately reviewed operation, not periodic retries.
PERMANENT_CLEANUP_BLOCKS = ("export_cleanup_ownership_unverified", "export_s3_cleanup_blocked")
# At most 10,000 attachment entries, each with a filename of up to 200 characters.
MANIFEST_LIMIT = 16 * 1024 * 1024
ROW_LIMIT = 100000
MESSAGE_PAGE = 100
EXCLUSIONS = [
    "internal_customer_notes",
    "internal_collaboration_notes",
    "staff_identity_and_notifications",
    "auth_tokens_and_credentials",
    "raw_model_tool_trace_and_arbitrary_metadata",
    "internal_message_protocol_rows",
    "other_customers",
    "personal_staff_memories",
    "shared_knowledge",
    "backups_and_provider_copies",
]


def bounded(db, stmt, *, lock_of=None):
    if lock_of is not None:
        stmt = stmt.with_for_update(of=lock_of, read=True, nowait=True)
    with reject_source_contention():
        rows = list(db.execute(stmt.limit(10001)))
    if len(rows) > 10000:
        raise AppError(
            409,
            "export_scope_too_large",
            "Review a narrower subject scope before exporting over 10000 related records",
        )
    return [[str(v) if isinstance(v, (UUID, datetime)) else v for v in row] for row in rows]


def attachment_entry(aid, conversation_id, filename, size, digest, *, portable):
    if not portable:
        return {"id": str(aid), "excluded": "internal_staff_attachment"}
    return {
        "id": str(aid),
        "conversation_id": str(conversation_id),
        "filename": checked_text(filename),
        "path": "attachments/" + str(aid),
        "size": size,
        "sha256": digest,
    }


def scope(db, context, cid, *, expected_attachments=None, check_available=None):
    def check():
        if check_available is not None:
            check_available()

    # Consent and manual memory changes take the customer row lock.
    reviewing_archive = expected_attachments is not None
    check()
    with reject_source_contention():
        customer = get_owned(
            db,
            Customer,
            context,
            cid,
            refresh=True,
            read_lock=reviewing_archive,
            nowait=reviewing_archive,
        )
    # New links and tickets take Customer or Conversation write locks.
    # Pin every linked conversation, including those without messages.
    check()
    links = bounded(
        db,
        select(Conversation.id, Conversation.version, Conversation.updated_at)
        .join(
            ConversationCustomer,
            (ConversationCustomer.tenant_id == Conversation.tenant_id)
            & (ConversationCustomer.conversation_id == Conversation.id),
        )
        .where(Conversation.tenant_id == context.tenant_id, ConversationCustomer.customer_id == cid)
        .order_by(Conversation.id),
        lock_of=Conversation if reviewing_archive else None,
    )
    cids = [UUID(row[0]) for row in links]
    # An administrator attests that the linked transcript belongs to this subject.
    # Explicitly reject mixed customer ticket ownership instead of guessing it away.
    check()
    if db.scalar(
        select(Ticket.id)
        .where(
            Ticket.tenant_id == context.tenant_id,
            or_(
                Ticket.conversation_id.in_(cids)
                & Ticket.customer_id.is_not(None)
                & (Ticket.customer_id != cid),
                (Ticket.customer_id == cid)
                & exists(
                    select(ConversationCustomer.id).where(
                        ConversationCustomer.tenant_id == context.tenant_id,
                        ConversationCustomer.conversation_id == Ticket.conversation_id,
                        ConversationCustomer.customer_id != cid,
                    )
                ),
            ),
        )
        .limit(1)
    ):
        raise AppError(
            409,
            "export_subject_conflict",
            "A linked conversation contains another customer's ticket",
        )
    check()
    tickets = bounded(
        db,
        select(Ticket.id, Ticket.version)
        .where(
            Ticket.tenant_id == context.tenant_id,
            or_(Ticket.customer_id == cid, Ticket.conversation_id.in_(cids)),
        )
        .order_by(Ticket.id),
        lock_of=Ticket if reviewing_archive else None,
    )
    check()
    attachments = bounded(
        db,
        select(
            ConversationAttachment.id,
            ConversationAttachment.conversation_id,
            ConversationAttachment.sha256,
            ConversationAttachment.status,
            ConversationAttachment.public,
            ConversationAttachment.filename,
            ConversationAttachment.visitor_session_id,
            ConversationAttachment.size_bytes,
            VisitorSession.conversation_id,
        )
        .outerjoin(
            VisitorSession,
            (VisitorSession.tenant_id == ConversationAttachment.tenant_id)
            & (VisitorSession.id == ConversationAttachment.visitor_session_id),
        )
        .where(
            ConversationAttachment.tenant_id == context.tenant_id,
            ConversationAttachment.conversation_id.in_(cids),
        )
        .order_by(ConversationAttachment.id),
    )
    if expected_attachments is not None and len(attachments) != len(expected_attachments):
        raise AppError(409, "export_scope_changed", "The attachment set changed after export")
    for index, attachment in enumerate(attachments):
        aid, conv_id, digest, status, public = attachment[:5]
        filename, visitor_id, size, visitor_conv = attachment[5:]
        portable = public or visitor_id is not None
        if expected_attachments is None:
            if portable:
                checked_text(filename)
            continue
        if portable and (status != "ready" or (visitor_id is not None and visitor_conv != conv_id)):
            raise AppError(409, "export_source_unavailable", "An attachment source is unavailable")
        entry = attachment_entry(aid, conv_id, filename, size, digest, portable=portable)
        if entry != expected_attachments[index]:
            raise AppError(409, "export_scope_changed", "An attachment source changed after export")
    # Background expiry updates memory rows directly, without locking Customer.
    check()
    memories = bounded(
        db,
        select(
            CustomerMemory.id,
            CustomerMemory.version,
            CustomerMemory.deleted_at,
            CustomerMemory.expires_at,
        )
        .where(CustomerMemory.tenant_id == context.tenant_id, CustomerMemory.customer_id == cid)
        .order_by(CustomerMemory.id),
        lock_of=CustomerMemory if reviewing_archive else None,
    )
    memory_checked_at = datetime.now(UTC)
    check()
    if customer.memory_enabled and db.scalar(
        select(CustomerMemory.id)
        .where(
            CustomerMemory.tenant_id == context.tenant_id,
            CustomerMemory.customer_id == cid,
            CustomerMemory.deleted_at.is_(None),
            CustomerMemory.expires_at > memory_checked_at,
            ~customer_memory.visitor_source(
                CustomerMemory.source_message_id,
                CustomerMemory.source_conversation_id,
                CustomerMemory.tenant_id,
            ),
        )
        .limit(1)
    ):
        raise AppError(
            409,
            "customer_memory_source_unverified",
            "Review or withdraw customer memories with unverified visitor provenance before export",
        )
    check()
    feedback = bounded(
        db,
        select(VisitorFeedback.id, VisitorFeedback.updated_at)
        .where(
            VisitorFeedback.tenant_id == context.tenant_id,
            VisitorFeedback.conversation_id.in_(cids),
        )
        .order_by(VisitorFeedback.id),
    )
    check()
    message_counts = bounded(
        db,
        select(Message.conversation_id, func.count(), func.max(Message.created_at))
        .where(Message.tenant_id == context.tenant_id, Message.conversation_id.in_(cids))
        .group_by(Message.conversation_id)
        .order_by(Message.conversation_id),
    )
    check()
    if sum(row[1] for row in message_counts) > ROW_LIMIT:
        raise AppError(
            409, "export_scope_too_large", "Transcript exceeds the bounded portability batch"
        )
    snapshot = {
        "policy": POLICY,
        "customer_id": str(cid),
        "customer_version": customer.version,
        "conversations": links,
        "tickets": tickets,
        # The archive manifest binds filename and source for download but does not change v1 digests.
        "attachments": [row[:5] for row in attachments],
        "memories": memories,
        "exportable_memory_ids": [
            row[0]
            for row in memories
            if customer.memory_enabled
            and row[2] is None
            and datetime.fromisoformat(row[3]) > memory_checked_at
        ],
        "feedback": feedback,
        "messages": message_counts,
    }
    return snapshot


def preview(db, context, cid):
    data = scope(db, context, cid)
    return {
        "scope": data,
        "scope_digest": confirmation(data),
        "policy": POLICY,
        "excluded": EXCLUSIONS,
        "requires_review": "Confirm linked transcripts/files concern this customer; third-party content needs authorized review. No automated complete PII classifier.",
        "identity_assurance": "staff_confirmed_not_customer_login",
        "artifact_expiry_hours": 24,
        "physical_cleanup": "local_supported_s3_version_erasure_BLOCKED",
    }


def create(db, context, cid, data, request):
    context = locked_staff_context(db, context, request, admin=True)
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
        {"key": f"customer-export:{context.tenant_id}:{context.user_id}:{data.request_key}"},
    )
    previous = db.scalar(
        select(CustomerExport).where(
            CustomerExport.tenant_id == context.tenant_id,
            CustomerExport.requested_by == context.user_id,
            CustomerExport.request_key == data.request_key,
        )
    )
    if previous:
        if previous.customer_id != cid or previous.scope_digest != data.scope_digest:
            raise AppError(409, "idempotency_conflict", "Export key belongs to another scope")
        return previous
    snapshot = scope(db, context, cid)
    if confirmation(snapshot) != data.scope_digest:
        raise AppError(409, "export_scope_changed", "Preview changed; review the current scope")
    # Different request keys must share the same capacity check and insert.
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
        {"key": f"customer-export-capacity:{context.tenant_id}"},
    )
    pending = db.scalar(
        select(func.count())
        .select_from(CustomerExport)
        .where(
            CustomerExport.tenant_id == context.tenant_id,
            or_(
                CustomerExport.status.in_(["REQUESTED", "BUILDING", "READY"]),
                (CustomerExport.status == "FAILED") & (CustomerExport.parts != []),
            ),
            CustomerExport.expires_at > datetime.now(UTC),
        )
    )
    if pending >= 10:
        raise AppError(429, "export_capacity", "Expire existing exports before creating more")
    row = CustomerExport(
        tenant_id=context.tenant_id,
        customer_id=cid,
        requested_by=context.user_id,
        auth_session_id=request.state.session_id,
        request_key=data.request_key,
        scope=snapshot,
        scope_digest=data.scope_digest,
        parts=[],
        manifest={},
        expires_at=datetime.now(UTC) + timedelta(hours=24),
    )
    db.add(row)
    db.flush()
    record(
        db,
        request,
        "customer_export.request",
        "customer_export",
        row.id,
        tenant_id=context.tenant_id,
        details={"customer_id": str(cid), "scope_digest": row.scope_digest, "policy": POLICY},
    )
    return row


def accessible(db, context, eid, request):
    context = locked_staff_context(db, context, request, admin=True)
    with reject_source_contention():
        row = get_owned(db, CustomerExport, context, eid, read_lock=True, nowait=True)
    if row.requested_by != context.user_id:
        raise forbidden()
    return row, context


def exportable_message(row, metadata):
    return row.role == "user" or (
        row.role == "assistant"
        and (row.source in {"manual", "rag"} or metadata.get("final") is True)
    )


def transcript_pages(db, context, snapshot, request, *, building=False, check_available=None):
    for value, count, _ in snapshot["messages"]:
        cid, cursor = UUID(value), None
        while count:
            if check_available is not None:
                check_available()
            size = min(MESSAGE_PAGE, count)
            if building:
                # The outer REPEATABLE READ snapshot remains stable. Release
                # source locks before processing the next page or archive I/O.
                with db.begin_nested() as page:
                    rows, expires_at = conversations.history(
                        db, context, cid, size, 0, request, after=cursor
                    )
                    rows = [MessageOut.model_validate(row) for row in rows]
                    page.rollback()
            else:
                rows, expires_at = conversations.history(
                    db, context, cid, size, 0, request, after=cursor
                )
            if len(rows) != size:
                raise AppError(409, "export_scope_changed", "Transcript changed during review")
            yield cid, rows, expires_at
            cursor, count = rows[-1].id, count - size


def message_metadata(message, *, redacted_error="export_source_unavailable"):
    metadata = message.message_metadata if isinstance(message, Message) else message.metadata
    if metadata.get("redacted"):
        raise AppError(
            409,
            redacted_error,
            "Transcript source or delivery authorization is unavailable",
        )
    return metadata


def verified_binding(message, *, capture=True):
    metadata = message_metadata(message)
    if exportable_message(message, metadata):
        checked_text(message.content)
        if (
            capture
            and message.role != "user"
            and (message.source in {"agent", "rag"} or "reply_draft_id" in metadata)
        ):
            return (
                message.source,
                message.model_call_id,
                metadata.get("reply_draft_id"),
                hashlib.sha256(message.content.encode()).digest(),
            )
    return None


def verify_transcripts(
    db,
    context,
    snapshot,
    request,
    *,
    capture_sources=False,
    check_available=None,
    memory_expires_at=None,
):
    # Plain messages are append-only. Recheck only the exported messages whose
    # model, draft, memory or tool dependencies can lose authorization mid-stream.
    sources = []
    expires_at = memory_expires_at

    def check_page():
        if check_available is not None:
            check_available()
        check_memory_expiry(expires_at)

    for cid, rows, page_expires_at in transcript_pages(
        db, context, snapshot, request, check_available=check_page
    ):
        if page_expires_at is not None:
            expires_at = page_expires_at if expires_at is None else min(expires_at, page_expires_at)
        check_page()
        bindings = {
            row.id: binding
            for row in rows
            if (binding := verified_binding(row, capture=capture_sources)) is not None
        }
        if bindings:
            sources.append((cid, bindings))
    return sources, expires_at


def verify_transcript_sources(db, context, sources, request, expires_at, stopped):
    for cid, expected in sources:
        check_transfer(expires_at, stopped)
        rows, page_expires_at = conversations.history(
            db, context, cid, MESSAGE_PAGE, 0, request, message_ids=list(expected)
        )
        if {row.id: verified_binding(row) for row in rows} != expected:
            raise AppError(
                409, "export_source_unavailable", "Transcript source changed after review"
            )
        if page_expires_at is not None:
            expires_at = min(expires_at, page_expires_at)
    check_transfer(expires_at, stopped)
    return expires_at


def memory_delivery_expiry(snapshot, transcript_expires_at=None):
    exportable_ids = set(snapshot["exportable_memory_ids"])
    expirations = [
        datetime.fromisoformat(expires_at)
        for mid, _, _, expires_at in snapshot["memories"]
        if mid in exportable_ids
    ]
    if transcript_expires_at is not None:
        expirations.append(transcript_expires_at)
    return min(expirations, default=None)


def check_memory_expiry(expires_at):
    if expires_at is not None and expires_at <= datetime.now(UTC):
        raise AppError(409, "export_source_unavailable", "Export memory expired during review")


def checked_text(value):
    if sensitive(value):
        raise AppError(
            409,
            "export_sensitive_content",
            "Known credential material requires source review before portability",
        )
    return value


def build(db, context, job, request, target):
    """Called in one REPEATABLE READ snapshot. JSONL is written row by row."""
    current = scope(db, context, job.customer_id)
    if confirmation(current) != job.scope_digest:
        raise AppError(409, "export_scope_changed", "The confirmed scope changed before snapshot")
    cids = [UUID(x[0]) for x in current["conversations"]]
    tids = [UUID(x[0]) for x in current["tickets"]]
    exportable_memories = {UUID(value) for value in current["exportable_memory_ids"]}
    customer = get_owned(db, Customer, context, job.customer_id)
    count, files = 0, []
    transcript_expirations = []
    protocol_rows_excluded = 0
    deadline = time.monotonic() + 480

    def lines(archive, name, iterable):
        nonlocal count
        with archive.open(name, "w") as stream:
            for item in iterable:
                count += 1
                if (
                    count > ROW_LIMIT
                    or target.tell() > ARCHIVE_LIMIT
                    or time.monotonic() > deadline
                ):
                    raise AppError(
                        409, "export_scope_too_large", "Export exceeds the bounded archive limit"
                    )
                value = json.dumps(item, ensure_ascii=False, default=str, separators=(",", ":"))
                checked_text(value)
                stream.write((value + "\n").encode())
        files.append(name)

    def records(model, predicate):
        return db.scalars(
            select(model)
            .where(model.tenant_id == context.tenant_id, predicate)
            .order_by(model.id)
            .execution_options(yield_per=100)
        )

    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        lines(
            archive,
            "customer.jsonl",
            [
                {
                    key: getattr(customer, key)
                    for key in (
                        "id",
                        "name",
                        "email",
                        "phone",
                        "external_ref",
                        "tags",
                        "status",
                        "created_at",
                        "updated_at",
                    )
                }
            ],
        )
        lines(
            archive,
            "identity_links.jsonl",
            (
                {
                    "conversation_id": x[0],
                    "method": "staff_confirmed",
                    "verified_customer_login": False,
                }
                for x in current["conversations"]
            ),
        )
        lines(
            archive,
            "conversations.jsonl",
            (
                {
                    key: getattr(row, key)
                    for key in (
                        "id",
                        "subject",
                        "channel",
                        "status",
                        "support_state",
                        "created_at",
                        "updated_at",
                    )
                }
                for row in records(Conversation, Conversation.id.in_(cids))
            ),
        )

        def messages():
            nonlocal protocol_rows_excluded
            for _, batch, expires_at in transcript_pages(
                db, context, current, request, building=True
            ):
                check_memory_expiry(expires_at)
                if expires_at is not None:
                    transcript_expirations.append(expires_at)
                for row in batch:
                    metadata = message_metadata(row, redacted_error="export_source_denied")
                    if not exportable_message(row, metadata):
                        protocol_rows_excluded += 1
                        continue
                    yield {
                        "id": row.id,
                        "conversation_id": row.conversation_id,
                        "role": row.role,
                        "content": checked_text(row.content),
                        "source": row.source,
                        "created_at": row.created_at,
                    }

        lines(archive, "messages.jsonl", messages())
        lines(
            archive,
            "tickets.jsonl",
            (
                {
                    key: getattr(row, key)
                    for key in (
                        "id",
                        "customer_id",
                        "conversation_id",
                        "title",
                        "description",
                        "status",
                        "priority",
                        "due_at",
                        "resolved_at",
                        "version",
                        "created_at",
                        "updated_at",
                    )
                }
                for row in records(Ticket, Ticket.id.in_(tids))
            ),
        )
        # Audit event/transition metadata is allowed; staff identities and arbitrary
        # details/notes are excluded by policy, never copied as raw JSON.
        lines(
            archive,
            "ticket_events.jsonl",
            (
                {
                    "id": row.id,
                    "ticket_id": row.ticket_id,
                    "action": row.action,
                    "created_at": row.created_at,
                    "changes": {
                        key: value
                        for key, value in row.details.get("changes", {}).items()
                        if key in {"status", "priority", "due_at", "resolved_at"}
                    },
                }
                for row in records(TicketEvent, TicketEvent.ticket_id.in_(tids))
            ),
        )
        now = datetime.now(UTC)
        lines(
            archive,
            "customer_memories.jsonl",
            (
                {
                    "id": row.id,
                    "source_conversation_id": row.source_conversation_id,
                    "source_message_id": row.source_message_id,
                    "content": row.content if row.id in exportable_memories else None,
                    "withdrawn": row.deleted_at is not None,
                    "expires_at": row.expires_at,
                }
                for row in records(CustomerMemory, CustomerMemory.customer_id == job.customer_id)
            ),
        )
        lines(
            archive,
            "feedback.jsonl",
            (
                {
                    key: getattr(row, key)
                    for key in (
                        "id",
                        "conversation_id",
                        "rating",
                        "comment",
                        "created_at",
                        "updated_at",
                    )
                }
                for row in records(VisitorFeedback, VisitorFeedback.conversation_id.in_(cids))
            ),
        )
        lines(
            archive,
            "activity.jsonl",
            (
                {
                    "id": row.id,
                    "action": row.action,
                    "resource_type": row.resource_type,
                    "resource_id": row.resource_id,
                    "created_at": row.created_at,
                }
                for row in records(
                    AuditEvent,
                    or_(
                        (AuditEvent.resource_type == "customer")
                        & (AuditEvent.resource_id == job.customer_id),
                        AuditEvent.action.in_(
                            [
                                "customer_memory.confirm",
                                "customer_memory.forget",
                                "conversation.customer_link",
                            ]
                        )
                        & (AuditEvent.details["customer_id"].as_string() == str(job.customer_id)),
                        (AuditEvent.resource_type == "ticket") & AuditEvent.resource_id.in_(tids),
                        (AuditEvent.resource_type == "conversation")
                        & AuditEvent.resource_id.in_(cids),
                    ),
                )
            ),
        )
        attachments = []
        for row in records(
            ConversationAttachment, ConversationAttachment.conversation_id.in_(cids)
        ):
            entry = attachment_entry(
                row.id,
                row.conversation_id,
                row.filename,
                row.size_bytes,
                row.sha256,
                portable=row.public or row.visitor_session_id is not None,
            )
            attachments.append(entry)
            if "excluded" in entry:
                continue
            if row.status != "ready":
                raise AppError(
                    409, "export_attachment_unavailable", "An export attachment is not ready"
                )
            if row.visitor_session_id:
                visitor = db.get(VisitorSession, row.visitor_session_id)
                if visitor is None or visitor.conversation_id != row.conversation_id:
                    raise AppError(
                        409,
                        "export_subject_conflict",
                        "Attachment owner does not match its conversation",
                    )
            content = request.app.state.storage.read(context.tenant_id, row.id)
            if hashlib.sha256(content).hexdigest() != row.sha256:
                raise AppError(409, "export_attachment_unavailable", "Attachment integrity failed")
            if row.media_type.startswith("text/"):
                checked_text(content.decode("utf-8", errors="replace"))
            archive.writestr(entry["path"], content)
            if target.tell() > ARCHIVE_LIMIT or time.monotonic() > deadline:
                raise AppError(409, "export_scope_too_large", "Export file size exceeded")
        manifest = {
            "format": "kefuagent.customer-portability.v1",
            "policy": POLICY,
            "scope_digest": job.scope_digest,
            "internal_message_protocol_rows_excluded": protocol_rows_excluded,
            "snapshot_at": now.isoformat(),
            "customer_id": str(job.customer_id),
            "complete_within_confirmed_policy": True,
            "identity": "staff_confirmed_only_no_separate_CustomerIdentity",
            "files": files,
            "attachments": attachments,
            "excluded": EXCLUSIONS,
            "relation": "immutable ConversationCustomer -> conversation/messages/files/feedback; customer or linked conversation -> tickets -> events; customer -> memory",
            "sensitive_data_review": "administrator_attested_plus_known_credential_pattern_blocking; not_complete_DLP",
            "missing": [],
        }
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, default=str))
    target.flush()
    if target.tell() > ARCHIVE_LIMIT:
        raise AppError(409, "export_scope_too_large", "Export file size exceeded")
    expires_at = memory_delivery_expiry(current, min(transcript_expirations, default=None))
    check_memory_expiry(expires_at)
    return manifest, expires_at


def require_build_lease(row, token):
    now = datetime.now(UTC)
    if (
        row.status != "BUILDING"
        or row.lease_token != token
        or row.lease_until is None
        or row.lease_until <= now
        or row.expires_at <= now
    ):
        raise AppError(409, "export_scope_changed", "Export build is no longer authorized")


def locked_job(db, tid, eid):
    return db.scalar(
        select(CustomerExport)
        .where(CustomerExport.tenant_id == tid, CustomerExport.id == eid)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def export_part_id(eid, ordinal):
    return uuid5(eid, f"customer-export-part:{ordinal}")


def process_one(db, tid, state):
    now = datetime.now(UTC)
    row = db.scalar(
        select(CustomerExport)
        .where(
            CustomerExport.tenant_id == tid,
            or_(
                (CustomerExport.status == "REQUESTED") & (CustomerExport.expires_at > now),
                (CustomerExport.status == "BUILDING") & (CustomerExport.lease_until <= now),
            ),
        )
        .order_by(CustomerExport.created_at)
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    if not row:
        return background.BatchResult.IDLE
    if row.status == "BUILDING":
        row.status, row.error_category = "FAILED", "export_interrupted"
        row.lease_token, row.lease_until = None, None
        record(
            db,
            background.request_for(state),
            "customer_export.failed",
            "customer_export",
            row.id,
            tenant_id=tid,
            outcome="failure",
            reason="export_interrupted",
        )
        db.commit()
        return background.BatchResult.FAILED
    eid, token = row.id, uuid4()
    row.status, row.lease_token, row.lease_until = (
        "BUILDING",
        token,
        datetime.now(UTC) + timedelta(minutes=10),
    )
    request = background.request_for(state, row)
    db.commit()
    try:
        # First operation of a new transaction, before any tenant/auth query.
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        set_tenant(db, tid)
        row = db.get(CustomerExport, eid, populate_existing=True)
        context = background.identity(db, row, request, admin=True)
        require_build_lease(row, token)
        with tempfile.TemporaryFile() as archive:
            manifest, memory_expires_at = build(db, context, row, request, archive)
            archive.seek(0)
            parts = []
            storage = state.storage
            local = isinstance(storage, LocalDocumentStorage)
            location = storage.register_location(tid) if local else "s3"
            while chunk := archive.read(PART_SIZE):
                ordinal = len(parts)
                parts.append(
                    {
                        "id": str(export_part_id(eid, ordinal)),
                        "ordinal": ordinal,
                        "storage_location": location,
                        "size": len(chunk),
                        "sha256": hashlib.sha256(chunk).hexdigest(),
                    }
                )
            # Claim the manifest under the same lock as expiry cleanup. In this
            # repeatable-read transaction a concurrent row change aborts rather
            # than allowing cleanup to miss a newly published manifest.
            with reject_source_contention():
                row = locked_job(db, tid, eid)
            require_build_lease(row, token)
            check_memory_expiry(memory_expires_at)
            row.parts = parts  # Ownership is durable before any external write.
            db.commit()
            archive.seek(0)
            set_tenant(db, tid)
            # Cleanup and lease recovery take this same row lock. Keep the manifest
            # durable and serialize storage writes with their claim of the job.
            row = locked_job(db, tid, eid)
            for part in parts:
                require_build_lease(row, token)
                check_memory_expiry(memory_expires_at)
                chunk = archive.read(part["size"])
                if (
                    len(chunk) != part["size"]
                    or hashlib.sha256(chunk).hexdigest() != part["sha256"]
                ):
                    raise AppError(409, "export_integrity_failed", "Staged export part changed")
                if local:
                    storage.write(tid, UUID(part["id"]), chunk, expected_location=location)
                else:
                    storage.write(tid, UUID(part["id"]), chunk)
            db.commit()
        set_tenant(db, tid)
        row = db.get(CustomerExport, eid, populate_existing=True)
        context = background.identity(db, row, request, admin=True)
        row = locked_job(db, tid, eid)
        require_build_lease(row, token)
        snapshot = scope(db, context, row.customer_id, expected_attachments=manifest["attachments"])
        if confirmation(snapshot) != row.scope_digest:
            raise AppError(409, "export_scope_changed", "Scope or task changed before publication")
        _, transcript_expires_at = verify_transcripts(db, context, snapshot, request)
        memory_expires_at = memory_delivery_expiry(snapshot, transcript_expires_at)
        resume_context(db, context, request, admin=True)
        require_build_lease(row, token)
        check_memory_expiry(memory_expires_at)
        row.status, row.manifest = "READY", manifest
        row.lease_token, row.lease_until = None, None
        record(
            db,
            request,
            "customer_export.ready",
            "customer_export",
            eid,
            tenant_id=tid,
            details={"scope_digest": row.scope_digest, "parts": len(parts)},
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        set_tenant(db, tid)
        row = locked_job(db, tid, eid)
        if isinstance(exc, AppError):
            reason = exc.code
        elif isinstance(exc, OSError):
            reason = "export_storage_unavailable"
        else:
            reason = "export_failed"
        if row.status == "BUILDING" and row.lease_token == token:
            row.status, row.error_category = "FAILED", reason
            row.lease_token, row.lease_until = None, None
        record(
            db,
            request,
            "customer_export.failed",
            "customer_export",
            eid,
            tenant_id=tid,
            outcome="failure",
            reason=reason,
        )
        db.commit()
        return background.BatchResult.FAILED
    return background.BatchResult.PROCESSED


def verify_archive_manifest(archive, manifest):
    try:
        with zipfile.ZipFile(archive) as packed:
            if packed.namelist().count("manifest.json") != 1:
                raise zipfile.BadZipFile("Expected exactly one export manifest")
            with packed.open("manifest.json") as data:
                content = data.read(MANIFEST_LIMIT + 1)
        if len(content) <= MANIFEST_LIMIT and json.loads(content) == manifest:
            return
    except (KeyError, ValueError, OSError, RuntimeError, zipfile.BadZipFile):
        pass
    raise AppError(409, "export_integrity_failed", "Export manifest verification failed")


def check_download_deadline(expires_at):
    if expires_at <= datetime.now(UTC):
        raise AppError(409, "export_expired", "The download window has expired")


def check_connection(stopped):
    if stopped.is_set():
        raise AppError(409, "export_download_interrupted", "The download connection closed")


def check_transfer(expires_at, stopped):
    check_connection(stopped)
    check_download_deadline(expires_at)


def download(db, context, eid, request, stopped):
    check_connection(stopped)
    row, context = accessible(db, context, eid, request)
    expires_at, session_expires_at = row.expires_at, request.state.session_expires_at
    memory_expires_at = None

    def check_available():
        check_transfer(expires_at, stopped)
        if session_expires_at <= datetime.now(UTC):
            raise AppError(401, "authentication_required", "A valid bearer session is required")
        check_memory_expiry(memory_expires_at)

    check_available()
    if row.status != "READY":
        raise AppError(409, "export_not_ready", "Export has no published archive")
    manifest = row.manifest
    if (
        not isinstance(manifest, dict)
        or not isinstance(manifest.get("attachments"), list)
        or manifest.get("policy") != POLICY
        or manifest.get("scope_digest") != row.scope_digest
        or manifest.get("customer_id") != str(row.customer_id)
    ):
        raise AppError(409, "export_integrity_failed", "Export manifest is unavailable")
    attachments = manifest["attachments"]
    snapshot = scope(
        db,
        context,
        row.customer_id,
        expected_attachments=attachments,
        check_available=check_available,
    )
    if confirmation(snapshot) != row.scope_digest:
        raise AppError(
            409, "export_scope_changed", "Source changed; request a fresh reviewed export"
        )
    memory_expires_at = memory_delivery_expiry(snapshot)
    check_available()
    _, memory_expires_at = verify_transcripts(
        db,
        context,
        snapshot,
        request,
        check_available=check_available,
        memory_expires_at=memory_expires_at,
    )
    resume_context(db, context, request, admin=True)
    session_expires_at = min(session_expires_at, request.state.session_expires_at)
    check_available()
    parts, digest = row.parts, row.scope_digest
    db.commit()
    check_available()
    out = tempfile.TemporaryFile()
    try:
        for part in parts:
            check_available()
            try:
                content = request.app.state.storage.read(context.tenant_id, UUID(part["id"]))
            except OSError:
                raise AppError(
                    503, "export_storage_unavailable", "Export storage is unavailable"
                ) from None
            check_available()
            if (
                not 0 < len(content) <= PART_SIZE
                or len(content) != part["size"]
                or out.tell() + len(content) > ARCHIVE_LIMIT
                or hashlib.sha256(content).hexdigest() != part["sha256"]
            ):
                raise AppError(
                    409, "export_integrity_failed", "Export integrity verification failed"
                )
            out.write(content)
        check_available()
        size = out.tell()
        if size == 0:
            raise AppError(409, "export_integrity_failed", "Invalid export archive size")
        verify_archive_manifest(out, manifest)
        check_available()
        row, context = accessible(db, context, eid, request)
        expires_at = min(expires_at, row.expires_at)
        session_expires_at = min(session_expires_at, request.state.session_expires_at)
        check_available()
        if (
            row.status != "READY"
            or row.scope_digest != digest
            or row.manifest != manifest
            or row.parts != parts
        ):
            raise AppError(409, "export_scope_changed", "Source or export changed during download")
        snapshot = scope(
            db,
            context,
            row.customer_id,
            expected_attachments=attachments,
            check_available=check_available,
        )
        if confirmation(snapshot) != digest:
            raise AppError(409, "export_scope_changed", "Source changed during download")
        memory_expires_at = memory_delivery_expiry(snapshot, memory_expires_at)
        check_available()
        sources, memory_expires_at = verify_transcripts(
            db,
            context,
            snapshot,
            request,
            capture_sources=True,
            check_available=check_available,
            memory_expires_at=memory_expires_at,
        )
        resume_context(db, context, request, admin=True)
        session_expires_at = min(session_expires_at, request.state.session_expires_at)
        check_available()
        delivery_expires_at = min(expires_at, session_expires_at)
        if memory_expires_at is not None:
            delivery_expires_at = min(delivery_expires_at, memory_expires_at)
        record(
            db,
            request,
            "customer_export.download",
            "customer_export",
            eid,
            tenant_id=context.tenant_id,
            details={"scope_digest": digest, "delivery": "authorized"},
        )
        out.seek(0)
        # Keep ownership of the archive until the final audit commits.
        db.commit()
        check_available()
        chunks = download_chunks(
            out, request, context, eid, digest, attachments, sources, delivery_expires_at, stopped
        )
        return out, size, delivery_expires_at, chunks
    except BaseException:
        out.close()
        raise


def download_chunks(
    archive, request, context, eid, digest, attachments, sources, expires_at, stopped
):
    # Each review starts after the preceding write drains. The transaction
    # closes before yielding bytes to the ASGI response.
    def check_available():
        check_transfer(expires_at, stopped)

    while True:
        check_available()
        chunk = archive.read(PART_SIZE)
        if not chunk:
            return
        check_available()
        with reject_source_contention(), request.app.state.sessions.begin() as db:
            current = locked_staff_context(db, context, request, admin=True)
            expires_at = min(expires_at, request.state.session_expires_at)
            check_available()
            task = db.execute(
                select(CustomerExport.customer_id, CustomerExport.expires_at)
                .where(
                    CustomerExport.tenant_id == current.tenant_id,
                    CustomerExport.id == eid,
                    CustomerExport.requested_by == current.user_id,
                    CustomerExport.status == "READY",
                    CustomerExport.scope_digest == digest,
                )
                .with_for_update(read=True, nowait=True)
            ).one_or_none()
            if task is None:
                raise forbidden()
            expires_at = min(expires_at, task.expires_at)
            snapshot = scope(
                db,
                current,
                task.customer_id,
                expected_attachments=attachments,
                check_available=check_available,
            )
            if confirmation(snapshot) != digest:
                raise forbidden()
            memory_expires_at = memory_delivery_expiry(snapshot)
            if memory_expires_at is not None:
                expires_at = min(expires_at, memory_expires_at)
            expires_at = verify_transcript_sources(
                db, current, sources, request, expires_at, stopped
            )
            resume_context(db, current, request, admin=True)
            expires_at = min(expires_at, request.state.session_expires_at)
        check_available()
        yield chunk, expires_at


def cleanup_blocker(row, storage):
    # Old UUID-only registrations can still be integrity-checked for download.
    # An absent object is proof of idempotent removal only in its recorded scope.
    for part in row.parts:
        ordinal = part.get("ordinal") if isinstance(part, dict) else None
        if (
            type(ordinal) is not int
            or not 0 <= ordinal < ARCHIVE_LIMIT // PART_SIZE
            or part.get("id") != str(export_part_id(row.id, ordinal))
            or not isinstance(part.get("storage_location"), str)
        ):
            return "export_cleanup_ownership_unverified"
        if part["storage_location"] == "s3":
            return "export_s3_cleanup_blocked"
        if not isinstance(storage, LocalDocumentStorage):
            return "export_cleanup_location_changed"
    return None


def cleanup_one(db, tid, state):
    row = db.scalar(
        select(CustomerExport)
        .where(
            CustomerExport.tenant_id == tid,
            CustomerExport.expires_at <= datetime.now(UTC),
            CustomerExport.status != "DELETED",
            or_(
                CustomerExport.status != "CLEANUP_BLOCKED",
                CustomerExport.error_category.is_(None),
                CustomerExport.error_category.not_in(PERMANENT_CLEANUP_BLOCKS),
            ),
            or_(
                CustomerExport.lease_until.is_(None),
                CustomerExport.lease_until <= datetime.now(UTC),
            ),
        )
        .order_by(CustomerExport.updated_at)
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    if not row:
        return background.BatchResult.IDLE
    count = len(row.parts)
    storage = state.storage
    error = cleanup_blocker(row, storage)
    retry = error == "export_cleanup_location_changed"
    if error is None:
        # Keep the claim row locked through local deletion and its checkpoint.
        # A killed worker rolls back only the checkpoint. The same verified
        # keys can be removed idempotently on the next batch.
        failed = []
        location_changed = False
        for part in row.parts[:CLEANUP_BATCH]:
            try:
                storage.delete(tid, UUID(part["id"]), expected_location=part["storage_location"])
            except StorageLocationChanged:
                failed.append(part)
                location_changed = True
            except OSError:
                failed.append(part)
        row.parts = row.parts[CLEANUP_BATCH:] + failed
        retry = bool(failed)
        if failed or (row.parts and row.error_category == "export_storage_cleanup_failed"):
            error = "export_storage_cleanup_failed"
        if location_changed:
            error = "export_cleanup_location_changed"
    row.status = "CLEANUP_BLOCKED" if error else "EXPIRED" if row.parts else "DELETED"
    row.error_category = error
    row.lease_token = None
    row.lease_until = datetime.now(UTC) + timedelta(minutes=5) if retry else None
    record(
        db,
        background.request_for(state),
        "customer_export.cleanup",
        "customer_export",
        row.id,
        tenant_id=tid,
        outcome="failure" if error else "success",
        reason=error,
        details={"parts_removed": count - len(row.parts), "parts_remaining": len(row.parts)},
    )
    db.commit()
    return background.BatchResult.FAILED if error else background.BatchResult.PROCESSED
