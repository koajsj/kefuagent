import asyncio
import json
import logging
import re
import time
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from anyio import CancelScope
from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import ClientDisconnect

from support_agent.api import (
    administration,
    agents,
    attachments,
    audit,
    conversations,
    desk,
    identity,
    knowledge,
    model_access,
    product_capabilities,
    public_delivery,
    security_controls,
    tenants,
    tools,
    user_memory,
    workspace,
)
from support_agent.config import Settings
from support_agent.db import build_database, check_database
from support_agent.dependencies import Database
from support_agent.errors import AppError
from support_agent.http_delivery import StreamInterrupted
from support_agent.providers import OpenAICompatibleProvider
from support_agent.retrieval import PostgresFTSRetriever
from support_agent.schemas import ErrorOut
from support_agent.services.audit import record_failure
from support_agent.storage import document_storage
from support_agent.tool_runtime import ProcessToolRunner, default_registry
from support_agent.web_assets import REACT_WEB, ReactAssetsError, validate_react_assets

logger = logging.getLogger("support_agent")


def create_app(settings: Settings | None = None):
    if not logger.handlers:
        logger.addHandler(logging.StreamHandler())
        logger.propagate = False
    if logger.level == logging.NOTSET:
        logger.setLevel(logging.INFO)
    settings = settings or Settings()
    use_react = True
    try:
        validate_react_assets()
    except ReactAssetsError as exc:
        if settings.deployment_environment == "production":
            raise RuntimeError(
                f"{exc}. Install the formal React Web package before startup."
            ) from None
        logger.warning("React Web resources unavailable; using the development legacy interface")
        use_react = False
    engine, sessions = build_database(settings)

    @asynccontextmanager
    async def lifespan(app):
        # A missing or unsafe database is a startup failure, never silent SQLite fallback.
        try:
            await run_in_threadpool(check_database, engine)
            if settings.deployment_environment == "production":
                from support_agent.preflight import inspect

                report = await run_in_threadpool(inspect, settings, engine)
                if not report["ready"]:
                    raise RuntimeError("Production preflight refused startup")
        except (SQLAlchemyError, RuntimeError):
            engine.dispose()
            raise RuntimeError(
                "Startup checks failed; run preflight with the same runtime configuration"
            ) from None
        try:
            yield
        finally:
            app.state.shutting_down = True
            interrupted = None
            with CancelScope(shield=True):
                # Delivery can still start model work until all responses have stopped.
                for jobs in (
                    app.state.stream_deliveries,
                    app.state.stream_jobs,
                    app.state.ingress_jobs,
                ):
                    if jobs:
                        drained = asyncio.gather(*jobs, return_exceptions=True)
                        while not drained.done():
                            try:
                                await asyncio.shield(drained)
                            except asyncio.CancelledError as exc:
                                # A native cancellation must not abandon worker-owned I/O.
                                interrupted = exc
                engine.dispose()
            if interrupted is not None:
                raise interrupted

    app = FastAPI(
        title="KefuAgent 企业私有客服平台",
        version=version("support-agent-platform"),
        lifespan=lifespan,
        description="Single-enterprise private service desk with tenant RLS, verified knowledge and bounded, authorized tools.",
        responses={
            code: {"model": ErrorOut} for code in [401, 403, 404, 408, 409, 413, 422, 429, 500, 503]
        },
    )
    from support_agent.http_limits import IngressMiddleware

    app.state.ingress_jobs = set()
    app.state.stream_deliveries = set()
    app.state.stream_jobs = set()
    app.state.shutting_down = False
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessions = sessions
    app.state.storage = document_storage(settings)
    app.state.provider = OpenAICompatibleProvider(
        settings.model_allowed_hosts,
        enabled=settings.allow_external_models,
        private_hosts=settings.model_private_hosts,
    )
    from support_agent.demo_provider import DemoProvider

    app.state.demo_provider = DemoProvider()
    app.state.retriever = PostgresFTSRetriever()
    app.state.tool_registry = default_registry()
    app.state.tool_runner = ProcessToolRunner()

    def trace(inner):
        # Keep response I/O on the original ASGI send path. A middleware queue
        # can accept protected bytes before the server is ready to send them.
        async def handle(scope, receive, send):
            if scope["type"] != "http":
                return await inner(scope, receive, send)
            started = time.monotonic()
            request = Request(scope, receive)
            request.state.request_id = getattr(request.state, "request_id", None) or uuid4()
            upload_path = request.method == "POST" and re.fullmatch(
                r"/api/v1/(?:knowledge-bases/[0-9a-fA-F-]{36}/documents|conversations/[0-9a-fA-F-]{36}/attachments|public/[0-9a-fA-F-]{36}/sessions/[0-9a-fA-F-]{36}/attachments)",
                request.url.path,
            )
            limit = 5 * 1024 * 1024 + 65536 if upload_path else 131072
            buffered = bytearray()
            size = 0
            try:
                # Bound the entire request body phase, even for tiny fragments.
                async with asyncio.timeout(30):
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > limit:
                            break
                        buffered.extend(chunk)
            except TimeoutError:
                response = await error_response(
                    request, 408, "request_body_timeout", "Request body timed out"
                )
                return await response(scope, receive, send)
            except ClientDisconnect:
                response = await error_response(
                    request, 400, "request_disconnected", "Request was disconnected"
                )
                return await response(scope, receive, send)
            if size > limit:
                response = await error_response(
                    request, 413, "request_too_large", "Request body exceeds the route size limit"
                )
                return await response(scope, receive, send)

            body = bytes(buffered)
            del buffered
            response_started = False

            async def replay_body():
                nonlocal body
                if body is not None:
                    event = {"type": "http.request", "body": body, "more_body": False}
                    body = None
                    return event
                return await receive()

            async def traced_send(message):
                nonlocal response_started
                if message["type"] == "http.response.start":
                    response_started = True
                    headers = MutableHeaders(scope=message)
                    headers["X-Request-ID"] = str(request.state.request_id)
                    headers["Cache-Control"] = "no-store"
                    headers["X-Content-Type-Options"] = "nosniff"
                    headers["Referrer-Policy"] = "no-referrer"
                    if request.url.path == "/" or request.url.path.startswith(
                        ("/chat/", "/assets/")
                    ):
                        ancestors = getattr(request.state, "widget_ancestors", "'none'")
                        headers["Content-Security-Policy"] = (
                            f"default-src 'none'; script-src 'self'; style-src 'self' 'sha256-38RhXrc7EdReTKsOm23ZPOCUgniTUUcjky8QOOrQx6o='; connect-src 'self'; img-src 'self' data:; font-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors {ancestors}"
                        )
                    logger.info(
                        json.dumps(
                            {
                                "event": "http_request",
                                "request_id": str(request.state.request_id),
                                "method": request.method,
                                "route": getattr(scope.get("route"), "path", "unmatched"),
                                "status": message["status"],
                                "elapsed_ms": round((time.monotonic() - started) * 1000),
                            }
                        )
                    )
                await send(message)

            try:
                await inner(scope, replay_body, traced_send)
            except (ClientDisconnect, StreamInterrupted):
                # Leave an interrupted response incomplete so the server closes it.
                return
            except Exception:
                # Never log arbitrary exception values, including after headers were sent.
                logger.error(
                    json.dumps(
                        {"event": "unexpected_error", "request_id": str(request.state.request_id)}
                    )
                )
                if not response_started:
                    response = await error_response(
                        request, 500, "internal_error", "Unexpected server error"
                    )
                    await response(scope, replay_body, traced_send)

        return handle

    async def error_response(request, status, code, message):
        if not getattr(request.state, "audit_handled", False) and (
            request.method in {"POST", "PUT", "PATCH", "DELETE"} or status in {401, 403}
        ):

            def write_failure():
                try:
                    with sessions.begin() as db:
                        record_failure(db, request, code)
                except SQLAlchemyError:
                    logger.error(
                        json.dumps(
                            {
                                "event": "audit_unavailable",
                                "request_id": str(request.state.request_id),
                            }
                        )
                    )

            await run_in_threadpool(write_failure)
        return JSONResponse(
            status_code=status,
            content={
                "error": {"code": code, "message": message},
                "request_id": str(request.state.request_id),
            },
            headers={
                "X-Request-ID": str(request.state.request_id),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                **({"WWW-Authenticate": "Bearer"} if status == 401 else {}),
            },
        )

    @app.exception_handler(AppError)
    async def domain_error(request, exc):
        return await error_response(request, exc.status, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # No Pydantic `input`, `ctx`, field names or values that may contain secrets.
        return await error_response(request, 422, "validation_error", "Request validation failed")

    @app.exception_handler(IntegrityError)
    async def integrity_error(request, exc):
        return await error_response(
            request,
            409,
            "resource_conflict",
            "Resource conflicts with existing data or relationships",
        )

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request, exc):
        return await error_response(
            request,
            503,
            "database_unavailable",
            "Database operation unavailable; check state before retrying",
        )

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return await error_response(
            request, exc.status_code, "http_error", "Request cannot be processed"
        )

    router = APIRouter(prefix="/api/v1")

    @router.get("/health", tags=["Health"])
    def health(db: Database):
        db.execute(text("SELECT 1"))
        return {"status": "ok", "database": "ok"}

    @router.get("/health/live", tags=["Health"])
    def live():
        return {"status": "alive"}

    @router.get("/health/ready", tags=["Health"])
    def ready():
        try:
            check_database(engine)
        except (SQLAlchemyError, RuntimeError):
            return JSONResponse({"status": "not_ready"}, status_code=503)
        return {"status": "ready"}

    @router.get("/health/setup", tags=["Health"])
    def setup_health():
        from support_agent.preflight import inspect

        result = inspect(settings, engine)
        configured = result["ready"] and result["setup_complete"]
        return JSONResponse(
            {"status": "configured" if configured else "setup_required"},
            status_code=200 if configured else 503,
        )

    for module in [
        administration,
        security_controls,
        product_capabilities,
        attachments,
        desk,
        identity,
        tenants,
        agents,
        conversations,
        tools,
        audit,
        knowledge,
        model_access,
        user_memory,
        workspace,
        public_delivery,
    ]:
        router.include_router(module.router)
    app.include_router(router)
    web = Path(__file__).parent / "web"
    app.mount(
        "/assets",
        StaticFiles(directory=REACT_WEB / "assets" if use_react else web),
        name="web-assets",
    )

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse((REACT_WEB if use_react else web) / "index.html")

    @app.get("/chat/{pid}", include_in_schema=False)
    def public_chat(pid: UUID, site: UUID, request: Request, db: Database):
        from support_agent.models import WidgetSite
        from support_agent.services.public_delivery import locate
        from support_agent.services.widget_identity import ensure_site

        publication, _, _ = locate(db, pid, request)
        row = db.scalar(
            select(WidgetSite).where(
                WidgetSite.tenant_id == publication.tenant_id,
                WidgetSite.publication_id == pid,
                WidgetSite.id == site,
            )
        )
        ensure_site(row, active=True)
        request.state.widget_ancestors = row.origin
        return FileResponse(REACT_WEB / "index.html" if use_react else web / "public.html")

    @app.get("/widget.js", include_in_schema=False)
    def widget():
        return FileResponse(web / "widget.js", media_type="text/javascript")

    app.add_middleware(trace)
    app.add_middleware(
        IngressMiddleware, sessions=sessions, settings=settings, pending=app.state.ingress_jobs
    )
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=[urlsplit(settings.web_origin).hostname],
        www_redirect=False,
    )
    return app
