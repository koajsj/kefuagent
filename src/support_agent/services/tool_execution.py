"""Durable per-call authorization, reservation and terminal accounting."""

import hashlib
import json
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from jsonschema import Draft202012Validator
from sqlalchemy import func, select

from support_agent.db import set_tenant
from support_agent.dependencies import locked_staff_context, resume_context
from support_agent.errors import AppError
from support_agent.models import (
    AgentConfig,
    AgentTool,
    Conversation,
    Message,
    ModelCall,
    ToolDefinition,
    ToolExecution,
)
from support_agent.services import desk_tools
from support_agent.services.audit import record
from support_agent.services.resources import get_owned, reject_source_contention
from support_agent.services.tool_connectors import (
    PUBLIC_DENIED_KEYS,
    SNAPSHOT_KEYS,
    materialize,
    still_current,
)
from support_agent.stream_events import notify
from support_agent.tool_runtime import ToolFailure


def bound_capability(tool, registry):
    from support_agent.autonomy import decide

    capability = registry.get(tool.key, tool.version)
    if capability is None:
        return None, "tool_not_bound"
    expected = "read_only" if capability.read_only else "write"
    if tool.execution_type != expected:
        return None, "tool_not_bound"
    decision = decide(tool, capability, ceiling=2)
    if not decision.allowed and decision.reason != "approval_required":
        return None, decision.reason
    if tool.parameters != capability.parameters or tool.output_schema != capability.output_schema:
        return None, "tool_contract_mismatch"
    return capability, None


def public_tool_allowed(db, context, tool_id):
    from support_agent.services.public_delivery import public_tool_allowed as allowed

    return allowed(db, context, tool_id)


def proposal_allowed(tool, capability, context, config):
    from support_agent.autonomy import decide

    decision = decide(
        tool,
        capability,
        ceiling=config.behavior.get("autonomy_max_risk", 1),
        public=context.public_session_id is not None,
    )
    return decision.allowed or (
        decision.reason == "approval_required"
        and context.public_session_id is None
        and config.behavior.get("autonomy_max_risk", 1) >= 2
        and tool.key in desk_tools.COMMAND_KEYS
    )


def authorized_tools(db, context, config_id, registry, *, read_lock=False):
    config = get_owned(db, AgentConfig, context, config_id)

    query = (
        select(ToolDefinition)
        .join(
            AgentTool,
            (
                (AgentTool.tool_id == ToolDefinition.id)
                & (AgentTool.tenant_id == ToolDefinition.tenant_id)
            ),
        )
        .where(
            ToolDefinition.tenant_id == context.tenant_id,
            ToolDefinition.enabled.is_(True),
            AgentTool.agent_config_id == config_id,
            AgentTool.enabled.is_(True),
        )
        .order_by(ToolDefinition.key)
        .limit(33)
    )
    if read_lock:
        query = query.with_for_update(read=True, of=(ToolDefinition, AgentTool))
    tools = db.scalars(query.execution_options(populate_existing=True)).all()
    if len(tools) > 32:
        raise AppError(409, "too_many_tools", "At most 32 tool grants can be advertised")
    return [
        tool
        for tool in tools
        if (context.role == "admin" or "tenant:admin" not in tool.permissions)
        and (
            context.public_session_id is None
            or (tool.key not in PUBLIC_DENIED_KEYS and public_tool_allowed(db, context, tool.id))
        )
        and bound_capability(tool, registry)[1] is None
        and proposal_allowed(tool, registry.get(tool.key, tool.version), context, config)
    ]


def provider_tool_spec(tool):
    return {
        "type": "function",
        "function": {
            "name": tool.key,
            "description": tool.description,
            "parameters": tool.parameters,
        },
    }


def live_call(db, context, call_id):
    call = get_owned(db, ModelCall, context, call_id, lock=True)
    if call.status != "running" or call.lease_expires_at <= datetime.now(UTC):
        raise AppError(409, "execution_interrupted", "Turn is no longer active")
    return call


def audit_execution(db, context, row, request, phase):
    outcome = (
        "rejected"
        if row.status == "denied"
        else "failure"
        if row.status in {"failed", "timed_out"}
        else "success"
        if row.status == "succeeded"
        else "rejected"
    )
    # Reservation explicitly is not execution success.
    record(
        db,
        request,
        "tool_execution." + phase,
        "tool_execution",
        row.id,
        tenant_id=context.tenant_id,
        outcome=outcome,
        reason=row.error_category,
        details={
            "agent_config_id": str(row.agent_config_id),
            "tool_name": row.tool_name,
            "tool_call_id": row.tool_call_id,
            "model_call_id": str(row.model_call_id),
            "status": row.status,
            "permission_check": "denied" if row.status == "denied" else "passed",
            "delivery_error": row.delivery_error,
            "arguments": row.argument_summary,
            "elapsed_ms": row.elapsed_ms,
        },
    )


def finish_execution(
    db, context, row, request, status, reason=None, result=None, elapsed=None, delivery_error=None
):
    row.status = status
    row.error_category = reason
    row.result = result if not delivery_error else None
    row.delivery_error = delivery_error
    row.finished_at = datetime.now(UTC)
    row.elapsed_ms = elapsed
    audit_execution(db, context, row, request, "finish")
    db.flush()


def reconcile_executions(db, context, request, *, call_id=None, nowait=False):
    query = select(ToolExecution).where(
        ToolExecution.tenant_id == context.tenant_id,
        ToolExecution.status == "running",
        ToolExecution.lease_expires_at <= datetime.now(UTC),
    )
    if call_id is not None:
        query = query.where(ToolExecution.model_call_id == call_id)
    for row in db.scalars(
        query.order_by(ToolExecution.id)
        .limit(100)
        .with_for_update(nowait=nowait)
        .execution_options(populate_existing=True)
    ):
        finish_execution(db, context, row, request, "failed", "interrupted_result_unknown")


def parse_arguments(raw):
    def unique(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                raise ValueError
            result[k] = v
        return result

    try:
        if not isinstance(raw, str) or len(raw.encode()) > 16384:
            return None
        value = json.loads(
            raw,
            object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()),
        )
        return value if isinstance(value, dict) else None
    except (ValueError, RecursionError):
        return None


def check_authorization(
    db,
    context,
    call,
    tool,
    arguments,
    registry,
    *,
    validate_arguments=True,
    lock=True,
    approved=False,
    nowait=False,
):
    conversation = get_owned(
        db, Conversation, context, call.conversation_id, lock=lock, refresh=True
    )
    config = get_owned(db, AgentConfig, context, call.agent_config_id, lock=lock, refresh=True)
    if conversation.status != "open" or not config.enabled or config.version != call.config_version:
        return None, "agent_configuration_changed"
    if tool is None:
        return None, "tool_unavailable"
    grant_query = (
        select(AgentTool)
        .where(
            AgentTool.tenant_id == context.tenant_id,
            AgentTool.agent_config_id == config.id,
            AgentTool.tool_id == tool.id,
        )
        .execution_options(populate_existing=True)
    )
    if not lock and context.public_session_id is not None:
        grant_query = grant_query.with_for_update(read=True, nowait=nowait)
    grant = db.scalar(grant_query.with_for_update() if lock else grant_query)
    if (
        not tool.enabled
        or not grant
        or not grant.enabled
        or ("tenant:admin" in tool.permissions and context.role != "admin")
    ):
        return None, "tool_not_authorized"
    if context.public_session_id is not None and (
        tool.key in PUBLIC_DENIED_KEYS or not public_tool_allowed(db, context, tool.id)
    ):
        return None, "public_tool_denied"
    capability, reason = bound_capability(tool, registry)
    if reason:
        return None, reason
    if validate_arguments and (
        arguments is None or not Draft202012Validator(capability.parameters).is_valid(arguments)
    ):
        return None, "tool_arguments_invalid"
    from support_agent.autonomy import decide

    policy = decide(
        tool,
        capability,
        ceiling=config.behavior.get("autonomy_max_risk", 1),
        public=context.public_session_id is not None,
        approved=approved,
    )
    if not policy.allowed:
        return None, policy.reason
    return capability, None


def ensure_delivery(db, context, call, rows, request, *, nowait=False):
    from support_agent.services import user_memory

    # Flattened server-owned provenance survives later turns that paraphrase earlier tool answers.
    dependencies = (call.result or {}).get("tool_dependencies", [])
    linked = (
        db.scalars(
            select(ToolExecution).where(
                ToolExecution.tenant_id == context.tenant_id,
                ToolExecution.conversation_id == call.conversation_id,
                ToolExecution.id.in_(dependencies),
            )
        ).all()
        if dependencies
        else []
    )
    if len(linked) != len(set(dependencies)):
        raise AppError(
            409, "tool_dependency_unavailable", "Historical tool provenance is unavailable"
        )
    rows = list({row.id: row for row in [*rows, *linked]}.values())
    active_rows = [row for row in rows if row.status != "denied"]
    if active_rows:
        get_owned(db, Conversation, context, call.conversation_id, read_lock=True, nowait=nowait)
        if nowait:
            # History/export may carry locks from other calls or pages. Pin even
            # inherited Agent/grant bindings without waiting on a conflicting writer.
            for config_id in sorted({row.agent_config_id for row in active_rows}):
                get_owned(db, AgentConfig, context, config_id, read_lock=True, nowait=True)
    memory_expires_at = user_memory.ensure_delivery(db, context, call, lock=True, nowait=nowait)
    for row in active_rows:
        if row.delivery_error:
            raise AppError(409, row.delivery_error, "Tool payload delivery is no longer authorized")
        tool = get_owned(db, ToolDefinition, context, row.tool_id, read_lock=True, nowait=nowait)
        owner = (
            call
            if row.model_call_id == call.id
            else get_owned(db, ModelCall, context, row.model_call_id)
        )
        from support_agent.models import ToolApproval

        approved_receipt = (
            db.scalar(
                select(ToolApproval.id).where(
                    ToolApproval.tenant_id == context.tenant_id,
                    ToolApproval.execution_id == row.id,
                    ToolApproval.status == "EXECUTED",
                )
            )
            is not None
        )
        capability, reason = check_authorization(
            db,
            context,
            owner,
            tool,
            None,
            request.app.state.tool_registry,
            validate_arguments=False,
            lock=False,
            approved=approved_receipt,
            nowait=nowait,
        )
        if reason:
            raise AppError(409, reason, "Tool payload delivery is no longer authorized")
        if row.status == "succeeded":
            if not Draft202012Validator(capability.output_schema).is_valid(row.result):
                raise AppError(409, "tool_output_invalid", "Stored tool output is unavailable")
            if row.tool_name in SNAPSHOT_KEYS | desk_tools.ALL_KEYS:
                try:
                    current = still_current(
                        db,
                        context,
                        owner,
                        row.tool_name,
                        row.result,
                        request.app.state.retriever,
                        nowait=nowait,
                    )
                except ValueError:
                    # Legacy stored references may be strings that are not valid UUIDs.
                    current = False
                if not current:
                    raise AppError(
                        409, "tool_snapshot_changed", "Tool snapshot is no longer current"
                    )
    user_memory.check_delivery_expiry(memory_expires_at)
    return rows, memory_expires_at


def invoke(db, context, call_id, model_tool_call, request, *, deadline=None, approval_id=None):
    if approval_id is not None:
        from support_agent.services.approvals import execution_context

        context, gated_approver_id = execution_context(db, context, approval_id, request)
    else:
        context = (
            locked_staff_context(db, context, request)
            if model_tool_call.name in desk_tools.COMMAND_KEYS
            else resume_context(db, context, request)
        )
    # Consistent conversation -> call lock order across P2/P3 and direct execution.
    snapshot = get_owned(db, ModelCall, context, call_id)
    get_owned(db, Conversation, context, snapshot.conversation_id, lock=True)
    call = live_call(db, context, call_id)
    existing = db.scalar(
        select(ToolExecution).where(
            ToolExecution.tenant_id == context.tenant_id,
            ToolExecution.model_call_id == call_id,
            ToolExecution.tool_call_id == model_tool_call.id,
        )
    )
    raw = model_tool_call.arguments
    digest = hashlib.sha256((model_tool_call.name + "\n" + raw).encode()).hexdigest()
    if existing:
        if existing.argument_digest != digest:
            raise AppError(
                409, "tool_call_conflict", "Tool call identifier already has different input"
            )
        return existing
    arguments = parse_arguments(raw)
    get_owned(db, AgentConfig, context, call.agent_config_id, lock=True)
    tool = db.scalar(
        select(ToolDefinition)
        .where(
            ToolDefinition.tenant_id == context.tenant_id,
            ToolDefinition.key == model_tool_call.name,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    approval = None
    if approval_id is not None:
        from support_agent.services.approvals import check_execution

        if context.public_session_id is not None or tool is None:
            raise AppError(403, "approval_policy_denied", "Approval cannot authorize this context")
        approval = check_execution(
            db,
            context,
            approval_id,
            call,
            tool,
            arguments,
            request,
            gated_approver_id=gated_approver_id,
        )
    capability, reason = check_authorization(
        db,
        context,
        call,
        tool,
        arguments,
        request.app.state.tool_registry,
        approved=approval is not None,
    )
    from support_agent.autonomy import POLICY_VERSION, decide

    policy = (
        decide(tool, request.app.state.tool_registry.get(tool.key, tool.version), ceiling=2)
        if tool
        else None
    )
    record(
        db,
        request,
        "agent.policy",
        "model_call",
        call.id,
        tenant_id=context.tenant_id,
        outcome="rejected" if reason else "success",
        reason=reason,
        details={
            "policy_version": POLICY_VERSION,
            "tool_id": str(tool.id) if tool else None,
            "risk": policy.risk if policy else 4,
            "decision": "denied" if reason else "allowed",
        },
    )
    # Only trusted schema field names and presence are retained; no raw values or model-supplied keys.
    summary = {
        "field_count": len(arguments) if arguments is not None else 0,
        "values": "[REDACTED]",
    }
    row = ToolExecution(
        tenant_id=context.tenant_id,
        model_call_id=call_id,
        agent_config_id=call.agent_config_id,
        conversation_id=call.conversation_id,
        tool_id=tool.id if tool else None,
        tool_name=model_tool_call.name,
        tool_version=tool.version if tool else None,
        tool_call_id=model_tool_call.id,
        created_by=context.user_id,
        request_id=context.request_id,
        argument_digest=digest,
        argument_summary=summary,
        status="running",
        lease_expires_at=datetime.now(UTC)
        + timedelta(seconds=(capability.timeout_seconds if capability else 0) + 10),
    )
    db.add(row)
    db.flush()
    if reason:
        if (
            reason == "approval_required"
            and context.public_session_id is None
            and tool
            and arguments is not None
        ):
            from support_agent.services.approvals import propose_execution

            try:
                with db.begin_nested():
                    proposal = propose_execution(db, context, call, tool, arguments, row, request)
                    row.argument_summary = summary | {"approval_id": str(proposal.id)}
            except AppError as exc:
                record(
                    db,
                    request,
                    "approval.proposal_denied",
                    "tool_execution",
                    row.id,
                    tenant_id=context.tenant_id,
                    outcome="rejected",
                    reason=exc.code,
                )
        finish_execution(db, context, row, request, "denied", reason, elapsed=0)
        db.commit()
        return row
    call.phase = "tool_running"
    notify(request, "tool_running")
    audit_execution(db, context, row, request, "start")
    execution_id = row.id
    if capability.key in desk_tools.COMMAND_KEYS:
        if deadline is not None and time.monotonic() >= deadline:
            finish_execution(db, context, row, request, "timed_out", "tool_timeout", elapsed=0)
            db.commit()
            return row
        started = time.monotonic()
        # Database effects and terminal execution evidence commit atomically. A
        # savepoint preserves the rejection record without any partial business write.
        try:
            with db.begin_nested():
                result = desk_tools.execute(
                    db, context, call, row, capability.key, arguments, request
                )
                if not Draft202012Validator(capability.output_schema).is_valid(result):
                    raise AppError(
                        409, "tool_output_invalid", "Service command returned an invalid contract"
                    )
        except (AppError, ValueError) as exc:
            finish_execution(
                db,
                context,
                row,
                request,
                "denied",
                exc.code if isinstance(exc, AppError) else "tool_arguments_invalid",
                elapsed=int((time.monotonic() - started) * 1000),
            )
        else:
            finish_execution(
                db,
                context,
                row,
                request,
                "succeeded",
                result=result,
                elapsed=int((time.monotonic() - started) * 1000),
            )
        if approval is not None and row.status != "succeeded":
            approval.status = "REVOKED"
            approval.reason = "Execution was denied; submit a new reviewed operation"
        if approval is not None and row.status == "succeeded":
            approval.status = "EXECUTED"
            approval.execution_id = row.id
            from support_agent.services.audit import record as approval_audit

            approval_audit(
                db,
                request,
                "approval.executed",
                "tool_approval",
                approval.id,
                tenant_id=context.tenant_id,
                details={"execution_id": str(row.id), "payload_digest": approval.payload_digest},
            )
        if row.status == "succeeded" and capability.key == "human_handoff":
            from support_agent.services.agent_turns import finish

            finish(db, context, call, request, answer="已转交人工客服，请等待接入。")
        db.commit()
        return row
    tool_context = replace(
        context,
        conversation_id=call.conversation_id,
        agent_config_id=call.agent_config_id,
        model_call_id=call_id,
        tool_call_id=model_tool_call.id,
        execution_id=execution_id,
    )
    # Materialize under the same conversation lock as authorization. Only bounded data
    # crosses the subprocess boundary; the worker never receives a DB connection.
    runner_arguments = dict(arguments)
    if capability.key in SNAPSHOT_KEYS:
        runner_arguments["_snapshot"] = materialize(
            db, context, call, capability.key, arguments, request.app.state.retriever
        )
    db.commit()
    started = time.monotonic()
    result = None
    error = None
    try:
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ToolFailure("tool_timeout")
            capability = replace(
                capability, timeout_seconds=min(capability.timeout_seconds, remaining)
            )
        result = request.app.state.tool_runner.run(capability, runner_arguments, tool_context)
        if (
            not isinstance(result, dict)
            or len(json.dumps(result, allow_nan=False).encode()) > 8192
            or not Draft202012Validator(capability.output_schema).is_valid(result)
        ):
            error = "tool_output_invalid"
    except ToolFailure as exc:
        error = exc.category
    except Exception:
        error = "tool_internal_error"
    elapsed = int((time.monotonic() - started) * 1000)
    status = "timed_out" if error == "tool_timeout" else "failed" if error else "succeeded"
    try:
        context = resume_context(db, context, request)
    except AppError:
        db.rollback()
        set_tenant(db, context.tenant_id)
        row = get_owned(db, ToolExecution, context, execution_id, lock=True)
        if row.status == "running":
            finish_execution(
                db,
                context,
                row,
                request,
                status,
                error,
                elapsed=elapsed,
                delivery_error="access_revoked",
            )
        db.commit()
        raise
    get_owned(db, Conversation, context, tool_context.conversation_id, lock=True)
    call = live_call(db, context, call_id)
    get_owned(db, AgentConfig, context, call.agent_config_id, lock=True)
    row = get_owned(db, ToolExecution, context, execution_id, lock=True)
    if row.status != "running":
        return row
    # Post-execution revocation suppresses the payload; no result is delivered to model/user.
    tool = get_owned(db, ToolDefinition, context, row.tool_id, lock=True)
    _, reason = check_authorization(
        db, context, call, tool, arguments, request.app.state.tool_registry
    )
    if not reason and status == "succeeded" and capability.key in SNAPSHOT_KEYS:
        if not still_current(
            db, context, call, capability.key, result, request.app.state.retriever
        ):
            reason = "tool_snapshot_changed"
    if reason:
        finish_execution(
            db, context, row, request, status, error, elapsed=elapsed, delivery_error=reason
        )
    else:
        finish_execution(
            db,
            context,
            row,
            request,
            status,
            error,
            result if status == "succeeded" else None,
            elapsed,
        )
    db.commit()
    return row


def tool_message(db, context, row):
    payload = {
        "execution_id": str(row.id),
        "status": row.status,
        "data": row.result,
        "error_category": row.error_category,
    }
    content = json.dumps(payload, ensure_ascii=False)
    db.add(
        Message(
            tenant_id=context.tenant_id,
            created_by=context.user_id,
            conversation_id=row.conversation_id,
            model_call_id=row.model_call_id,
            source="agent",
            role="tool",
            content=content,
            created_at=func.clock_timestamp(),
            tool_call_id=row.tool_call_id,
            message_metadata={"execution_id": str(row.id)},
        )
    )
    return {"role": "tool", "tool_call_id": row.tool_call_id, "content": content}


def execution_view(db, context, row, request):
    from support_agent.tool_protocol import ExecutionOut

    view = ExecutionOut.model_validate(row)
    call = get_owned(db, ModelCall, context, row.model_call_id)
    with reject_source_contention():
        try:
            ensure_delivery(db, context, call, [row], request, nowait=True)
        except AppError as exc:
            return view.model_copy(update={"data": None, "delivery_error": exc.code})
    return view
