"""SSE delivery of authorized committed answers; never raw model reasoning/tool arguments."""

import asyncio
import json
import logging
import time
from contextlib import aclosing
from datetime import UTC, datetime
from queue import Empty, Queue
from typing import NamedTuple

from fastapi import Request
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from support_agent.dependencies import locked_staff_context, resume_context
from support_agent.errors import AppError, missing
from support_agent.http_delivery import AuthorizedStreamResponse, StreamChunk, StreamExpired
from support_agent.models import Conversation, ModelCall
from support_agent.public_schemas import VisitorMessageReceipt
from support_agent.services import agent_turns, model_runtime, public_delivery
from support_agent.services.audit import record_failure
from support_agent.services.resources import get_owned, reject_source_contention


def frame(event, data):
    body = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()
    return StreamChunk(body, terminal=event in {"completed", "pending", "failed", "timed_out"})


def failure_frame(error):
    return frame(
        "failed",
        {
            "error_category": error.code,
            "status_code": error.status,
            "result_unknown": True,
            "discard_deltas": True,
        },
    )


class DeliveryDeadline(NamedTuple):
    expires_at: datetime
    status: int
    code: str


def response(request, context, conversation_id, data, *, public=False):
    # This worker owns its Session. The request dependency closes before response I/O.
    queue = Queue(maxsize=64)
    scope = dict(request.scope)
    scope["state"] = dict(scope.get("state", {})) | {"stream_events": queue}
    work_request = Request(scope)
    delivery_request = Request(dict(request.scope, state=dict(request.scope.get("state", {}))))

    def authorize(candidate: DeliveryDeadline):
        if stream.expires_at is None or candidate.expires_at < stream.expires_at:
            stream.expires_at = candidate.expires_at
            stream.expiry_notice = failure_frame(
                AppError(candidate.status, candidate.code, "Stream authorization expired")
            ).body
        if stream.expires_at <= datetime.now(UTC):
            raise StreamExpired()

    def delivery_context(db):
        if public:
            current = public_delivery.resume_visitor(db, context, delivery_request, nowait=True)
            with reject_source_contention():
                return public_delivery.delivery_guard(db, current, delivery_request, nowait=True)
        current = locked_staff_context(db, context, delivery_request)
        get_owned(db, Conversation, current, conversation_id)
        return current

    def deadline(memory_expires_at=None):
        if public:
            return DeliveryDeadline(
                delivery_request.state.visitor_authorized_until,
                401,
                "visitor_authentication_required",
            )
        session_expires_at = delivery_request.state.session_expires_at
        if memory_expires_at is not None and memory_expires_at < session_expires_at:
            return DeliveryDeadline(memory_expires_at, 409, "user_memory_changed")
        return DeliveryDeadline(session_expires_at, 401, "authentication_required")

    def verify_access():
        with request.app.state.sessions.begin() as db:
            delivery_context(db)
            return deadline()

    async def check_access():
        authorize(await run_in_threadpool(verify_access))

    def work():
        try:
            with request.app.state.sessions() as db:
                current = (
                    public_delivery.resume_visitor(db, context, work_request, nowait=True)
                    if public
                    else resume_context(db, context, work_request)
                )
                result = (
                    public_delivery.turn(db, current, data, work_request, call_id_only=True)
                    if public
                    else agent_turns.turn(
                        db, current, conversation_id, data, work_request, call_id_only=True
                    )
                )
                db.commit()
                if isinstance(result, VisitorMessageReceipt):
                    return {"message_id": result.message_id}
                return {"call_id": result}
        except AppError as exc:
            try:
                with request.app.state.sessions.begin() as db:
                    record_failure(db, work_request, exc.code)
            except SQLAlchemyError:
                logging.getLogger("support_agent").error(
                    json.dumps(
                        {"event": "stream_audit_unavailable", "request_id": str(context.request_id)}
                    )
                )
            return {"error_category": exc.code, "status_code": exc.status, "result_unknown": True}
        except Exception:
            # Any interrupted durable reservation is reconciled by its existing lease mechanism.
            return {"error_category": "interrupted_result_unknown", "result_unknown": True}

    def snapshot(result):
        with request.app.state.sessions.begin() as db:
            current = delivery_context(db)
            if "message_id" in result:
                receipt = public_delivery.message_receipt(
                    db, current, result["message_id"], delivery_request
                ).model_dump(mode="json")
                return receipt, deadline()
            call = get_owned(db, ModelCall, current, result["call_id"])
            if (
                call.conversation_id != conversation_id
                or call.visitor_session_id != current.public_session_id
                or (not public and call.created_by != current.user_id)
            ):
                raise missing()
            if call.status == "running":
                resume_context(db, current, delivery_request)
                return {"status": "running", "call_id": str(call.id)}, deadline()
            if call.status == "failed":
                # Send only the durable outcome: failed runs can still contain tool data.
                unknown = (
                    call.error_category == "interrupted_result_unknown"
                    or any(
                        step.get("attempts") is None
                        or (
                            step.get("error_category")
                            in {"timeout", "network_error", "provider_internal_error"}
                            and not step.get("usage_complete")
                        )
                        for step in call.steps
                    )
                    or any(
                        row.status == "running"
                        or row.error_category == "interrupted_result_unknown"
                        or (row.tool_name == "human_handoff" and row.status == "succeeded")
                        for row in agent_turns.executions(db, current, call.id)
                    )
                )
                resume_context(db, current, delivery_request)
                outcome = {
                    "status": "failed",
                    "call_id": str(call.id),
                    "conversation_id": str(call.conversation_id),
                    "request_id": str(current.request_id),
                    "error_category": call.error_category,
                    "result_unknown": unknown,
                    "answer": "",
                    "citations": [],
                    "grounded": False,
                    "executions": [],
                }
                return outcome, deadline()
            if not public:
                get_owned(db, Conversation, current, conversation_id, read_lock=True)
            with reject_source_contention():
                reason = model_runtime.delivery_error(
                    db, current, call, delivery_request, nowait=public
                )
            if reason:
                raise AppError(409, reason, "Stream delivery is no longer authorized")
            outcome, memory_expires_at = agent_turns.output(db, current, call, delivery_request)
            return outcome.model_dump(mode="json"), deadline(memory_expires_at)

    async def checked_snapshot(result):
        value, expires_at = await run_in_threadpool(snapshot, result)
        authorize(expires_at)
        return value

    async def deliver():
        # Short checks run separately from the executor occupied by detached model jobs.
        await check_access()
        yield frame("stage", {"phase": "pending", "request_id": str(context.request_id)})
        # Shield lifetime from the streaming consumer: disconnect never cancels/restarts execution.
        jobs = request.app.state.stream_jobs
        if len(jobs) >= 32:
            await check_access()
            yield frame(
                "failed", {"error_category": "stream_capacity_exceeded", "result_unknown": False}
            )
            return
        job = asyncio.create_task(asyncio.to_thread(work))
        jobs.add(job)
        job.add_done_callback(jobs.discard)
        started = time.monotonic()
        heartbeat = started
        while not job.done() and not stream.stopped.is_set():
            try:
                while True:
                    event, value = queue.get_nowait()
                    await check_access()
                    yield frame(event, value)
            except Empty:
                pass
            now = time.monotonic()
            if now - started > 140:
                await check_access()
                yield frame(
                    "timed_out", {"error_category": "delivery_timeout", "result_unknown": True}
                )
                return
            if now - heartbeat > 10:
                await check_access()
                yield StreamChunk(b": keepalive\n\n")
                heartbeat = now
            await asyncio.sleep(0.03)
        if stream.stopped.is_set():
            return
        result = job.result()
        if "error_category" in result:
            await check_access()
            yield frame("failed", result)
            return
        final = await checked_snapshot(result)
        if final["status"] == "running":
            yield frame("pending", {"call_id": final["call_id"], "result_unknown": True})
            return
        if final["status"] == "failed":
            event = "timed_out" if "timeout" in (final["error_category"] or "") else "failed"
            yield frame(event, final)
            return
        # Backpressure can delay resumption. Recheck before each subsequent payload.
        for offset in range(0, len(final.get("answer", "")), 2048):
            if offset and await checked_snapshot(result) != final:
                raise AppError(409, "delivery_changed", "Stream delivery changed")
            yield frame(
                "delta",
                {"text": final["answer"][offset : offset + 2048], "call_id": final["call_id"]},
            )
        # No database transaction carries through a yield.
        if final.get("answer"):
            if await checked_snapshot(result) != final:
                raise AppError(409, "delivery_changed", "Stream delivery changed")
        yield frame("completed", final)

    async def events():
        try:
            async with aclosing(deliver()) as frames:
                async for event in frames:
                    yield event
        except AppError as exc:
            # The only remaining frame is a status code without protected data.
            stream.expires_at = None
            yield failure_frame(exc)
        except SQLAlchemyError:
            stream.expires_at = None
            yield frame(
                "failed",
                {
                    "error_category": "delivery_unavailable",
                    "result_unknown": True,
                    "discard_deltas": True,
                },
            )

    stream = AuthorizedStreamResponse(
        events(),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"},
    )
    return stream
