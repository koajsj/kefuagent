import logging
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.orm import Session

from support_agent.db import reject_source_contention, set_tenant
from support_agent.errors import AppError, forbidden
from support_agent.models import AuthSession, Membership, Tenant, User
from support_agent.security import token_digest
from support_agent.tool_protocol import ExecutionContext

_bearer = HTTPBearer(auto_error=False)


def get_db(request: Request):
    with request.app.state.sessions() as db:
        try:
            yield db
            # Separate pending SQL from a possible loss of COMMIT acknowledgement.
            with reject_source_contention():
                db.flush()
            try:
                with reject_source_contention():
                    db.commit()
            except DBAPIError as exc:
                sqlstate = getattr(exc.orig, "sqlstate", None) or ""
                if (
                    exc.connection_invalidated
                    or sqlstate.startswith("08")
                    or sqlstate in {"40003", "57P01", "57P02"}
                    or (not sqlstate and isinstance(exc, (InterfaceError, OperationalError)))
                ):
                    raise AppError(
                        503,
                        "transaction_outcome_unknown",
                        "The transaction outcome could not be confirmed; check state before retrying",
                    ) from None
                raise
        except Exception:
            try:
                db.rollback()
            except DBAPIError:
                db.invalidate()
                logging.getLogger("support_agent").warning(
                    "database_rollback_failed request_id=%s", request.state.request_id
                )
            raise


Database = Annotated[Session, Depends(get_db, scope="function")]


def current_user(
    request: Request,
    db: Database,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
):
    raw = credentials.credentials if credentials else None
    if credentials is None and "authorization" not in request.headers:
        raw = request.cookies.get("support_session")
        if raw and request.method not in {"GET", "HEAD", "OPTIONS"}:
            check_web_origin(request)
    if not raw or len(raw) > 256:
        raise AppError(401, "authentication_required", "A valid bearer session is required")
    session = db.scalar(
        select(AuthSession).where(
            AuthSession.token_hash == token_digest(raw),
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > datetime.now(UTC),
        )
    )
    user = db.get(User, session.user_id) if session else None
    if not user or user.status != "active":
        raise AppError(401, "authentication_required", "A valid bearer session is required")
    request.state.actor_id = user.id
    request.state.session_id = session.id
    return user


def check_web_origin(request):
    if request.headers.get("origin") != request.app.state.settings.web_origin:
        raise AppError(403, "origin_denied", "Use the configured same-origin Web application")


CurrentUser = Annotated[User, Depends(current_user)]


def platform_admin(user: CurrentUser):
    if not user.is_platform_admin:
        raise forbidden()
    return user


PlatformAdmin = Annotated[User, Depends(platform_admin)]


def tenant_context(
    request: Request, db: Database, user: CurrentUser, x_tenant_id: Annotated[UUID, Header()]
):
    link = db.scalar(
        select(Membership)
        .join(Tenant, Tenant.id == Membership.tenant_id)
        .where(
            Membership.tenant_id == x_tenant_id,
            Membership.user_id == user.id,
            Membership.status == "active",
            Tenant.status == "active",
        )
    )
    if not link:
        raise forbidden()
    set_tenant(db, link.tenant_id)
    db.execute(text("SELECT set_config('app.user_id', :user_id, true)"), {"user_id": str(user.id)})
    request.state.tenant_id = link.tenant_id
    return ExecutionContext(
        tenant_id=link.tenant_id,
        user_id=user.id,
        membership_id=link.id,
        role=link.role,
        request_id=request.state.request_id,
    )


TenantContext = Annotated[ExecutionContext, Depends(tenant_context)]


def tenant_admin(context: TenantContext):
    if context.role != "admin":
        raise forbidden()
    return context


TenantAdmin = Annotated[ExecutionContext, Depends(tenant_admin)]


def resume_context(db, context, request, *, admin=False):
    """Revalidate after an explicit transaction boundary, then restore transaction-local RLS."""
    from dataclasses import replace

    if context.public_session_id is not None:
        from support_agent.services.public_delivery import resume_visitor

        if admin:
            raise forbidden()
        return resume_visitor(db, context, request)
    user = db.get(User, context.user_id, populate_existing=True)
    auth = db.get(AuthSession, request.state.session_id, populate_existing=True)
    link = db.scalar(
        select(Membership)
        .join(Tenant, Tenant.id == Membership.tenant_id)
        .where(
            Membership.id == context.membership_id,
            Membership.user_id == context.user_id,
            Membership.tenant_id == context.tenant_id,
            Membership.status == "active",
            Tenant.status == "active",
        )
        .execution_options(populate_existing=True)
    )
    if (
        not user
        or user.status != "active"
        or not auth
        or auth.user_id != context.user_id
        or auth.revoked_at
        or auth.expires_at <= datetime.now(UTC)
    ):
        raise AppError(401, "authentication_required", "A valid bearer session is required")
    if not link or (admin and link.role != "admin"):
        raise forbidden()
    set_tenant(db, context.tenant_id)
    db.execute(
        text("SELECT set_config('app.user_id', :user_id, true)"),
        {"user_id": str(context.user_id)},
    )
    request.state.session_expires_at = auth.expires_at
    return replace(context, role=link.role)


def locked_staff_context(db, context, request, *, admin=False):
    from support_agent.db import authorization_gate

    if context.public_session_id is not None:
        raise forbidden()
    authorization_gate(db, user_id=context.user_id, tenant_id=context.tenant_id)
    return resume_context(db, context, request, admin=admin)


def staff_read_context(request: Request, db: Database, context: TenantContext):
    current = locked_staff_context(db, context, request)
    yield current
    # Function-scoped teardown runs after serialization and before DB commit/send.
    resume_context(db, current, request)


StaffReadContext = Annotated[ExecutionContext, Depends(staff_read_context, scope="function")]
