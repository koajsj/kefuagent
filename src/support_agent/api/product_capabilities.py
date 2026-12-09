"""Private product workflows; every endpoint uses staff identity and tenant RLS."""

from contextlib import ExitStack, aclosing
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from starlette.concurrency import iterate_in_threadpool, run_in_threadpool

from support_agent.dependencies import (
    Database,
    TenantAdmin,
    TenantContext,
    locked_staff_context,
    resume_context,
)
from support_agent.errors import AppError
from support_agent.http_delivery import AuthorizedStreamResponse, StreamChunk, StreamInterrupted
from support_agent.models import CustomerExport
from support_agent.product_schemas import (
    DraftAction,
    DraftCreate,
    DraftOut,
    ExportOut,
    ExportPreview,
    ExportRequest,
    IndexConfig,
    IndexOut,
    IndexRequest,
    IndexStatus,
    RetrievalInput,
    RetrievalOut,
)
from support_agent.services import customer_exports, drafts, search, vector_index

router = APIRouter(tags=["Private product capabilities"])


class ExportDownload(AuthorizedStreamResponse):
    def __init__(self, eid, request, context):
        self.eid, self.request, self.context = eid, request, context
        super().__init__(
            (),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="customer-export-{eid}.zip"',
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "X-Content-Type-Options": "nosniff",
                "X-Accel-Buffering": "no",
            },
        )

    def prepare(self):
        # The function-scoped request session closes before any response I/O.
        with ExitStack() as resources:
            with self.request.app.state.sessions() as db:
                archive, size, expires_at, chunks = customer_exports.download(
                    db, self.context, self.eid, self.request, self.stopped
                )
                resources.enter_context(archive)
                resources.callback(chunks.close)
            return resources.pop_all(), size, expires_at, chunks

    async def deliver(self, chunks, size):
        remaining = size
        try:
            async with aclosing(iterate_in_threadpool(chunks)) as parts:
                async for chunk, expires_at in parts:
                    self.expires_at = expires_at
                    remaining -= len(chunk)
                    yield StreamChunk(chunk, terminal=remaining == 0)
        except AppError:
            # Headers were sent. A changed source must truncate the ZIP.
            raise StreamInterrupted() from None

    async def stream_response(self, send):
        try:
            resources, size, expires_at, chunks = await run_in_threadpool(self.prepare)
        except AppError as exc:
            if self.stopped.is_set() and exc.code == "export_download_interrupted":
                return
            raise
        with resources:
            if self.stopped.is_set():
                return
            customer_exports.check_download_deadline(expires_at)
            self.expires_at = expires_at
            self.headers["Content-Length"] = str(size)
            self.body_iterator = self.deliver(chunks, size)
            await super().stream_response(send)


@router.get("/knowledge-bases/{kid}/index", response_model=IndexStatus)
def index_status(kid: UUID, db: Database, context: TenantAdmin):
    return vector_index.status(db, context, kid)


@router.put("/knowledge-bases/{kid}/index", response_model=IndexOut)
def index_config(
    kid: UUID, data: IndexConfig, request: Request, db: Database, context: TenantAdmin
):
    return vector_index.save(db, context, kid, data, request)


@router.post("/knowledge-bases/{kid}/index", response_model=IndexOut)
def index_queue(
    kid: UUID, data: IndexRequest, request: Request, db: Database, context: TenantAdmin
):
    return vector_index.queue(db, context, kid, data, request)


@router.post("/knowledge-bases/{kid}/diagnostics", response_model=RetrievalOut)
def retrieval(
    kid: UUID, data: RetrievalInput, request: Request, db: Database, context: TenantAdmin
):
    return search.diagnose(db, context, kid, data, request)


@router.get("/customers/{cid}/export-preview", response_model=ExportPreview)
def export_preview(cid: UUID, request: Request, db: Database, context: TenantAdmin):
    context = locked_staff_context(db, context, request, admin=True)
    result = customer_exports.preview(db, context, cid)
    resume_context(db, context, request, admin=True)
    return result


@router.post("/customers/{cid}/exports", response_model=ExportOut)
def export_request(
    cid: UUID, data: ExportRequest, request: Request, db: Database, context: TenantAdmin
):
    row = customer_exports.create(db, context, cid, data, request)
    resume_context(db, context, request, admin=True)
    return row


@router.get("/customers/{cid}/exports", response_model=list[ExportOut])
def export_list(
    cid: UUID,
    request: Request,
    db: Database,
    context: TenantAdmin,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    from support_agent.models import Customer
    from support_agent.services.resources import get_owned

    context = locked_staff_context(db, context, request, admin=True)
    get_owned(db, Customer, context, cid)
    rows = list(
        db.scalars(
            select(CustomerExport)
            .where(
                CustomerExport.tenant_id == context.tenant_id,
                CustomerExport.customer_id == cid,
                CustomerExport.requested_by == context.user_id,
            )
            .order_by(CustomerExport.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    )
    resume_context(db, context, request, admin=True)
    return rows


@router.get("/customer-exports/{eid}", response_model=ExportOut)
def export_detail(eid: UUID, request: Request, db: Database, context: TenantAdmin):
    row, context = customer_exports.accessible(db, context, eid, request)
    resume_context(db, context, request, admin=True)
    return row


@router.get(
    "/customer-exports/{eid}/content",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Authorized customer export ZIP",
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
            "headers": {"Content-Length": {"schema": {"type": "integer", "minimum": 1}}},
        }
    },
)
def export_download(eid: UUID, request: Request, context: TenantAdmin):
    return ExportDownload(eid, request, context)


@router.post("/conversations/{cid}/drafts", response_model=DraftOut)
def draft_create(
    cid: UUID, data: DraftCreate, request: Request, db: Database, context: TenantContext
):
    return drafts.create(db, context, cid, data, request)


@router.get("/conversations/{cid}/drafts", response_model=list[DraftOut])
def draft_list(
    cid: UUID,
    request: Request,
    db: Database,
    context: TenantContext,
    limit: int = Query(10, ge=1, le=50),
    offset: int = Query(0, ge=0),
):
    return drafts.listing(db, context, cid, request, limit=limit, offset=offset)


@router.get("/reply-drafts/{did}", response_model=DraftOut)
def draft_detail(did: UUID, request: Request, db: Database, context: TenantContext):
    return drafts.view(db, context, did, request)


@router.post("/reply-drafts/{did}/actions", response_model=DraftOut)
def draft_action(
    did: UUID, data: DraftAction, request: Request, db: Database, context: TenantContext
):
    return drafts.action(db, context, did, data, request)
