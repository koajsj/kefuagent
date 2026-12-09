"""Deliver protected streams directly through ASGI."""

import asyncio
from contextlib import aclosing
from datetime import UTC, datetime
from threading import Event
from typing import NamedTuple

from anyio import CancelScope
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse

from support_agent.errors import AppError

WRITE_TIMEOUT_SECONDS = 60.0


class StreamInterrupted(Exception):
    """End response I/O without completing a potentially truncated body."""


class StreamExpired(StreamInterrupted):
    """A protected write was rejected before passing it to ASGI."""


class StreamChunk(NamedTuple):
    body: bytes
    terminal: bool = False


class AuthorizedStreamResponse(StreamingResponse):
    def __init__(self, content, *, media_type, headers):
        self.stopped = Event()
        self.expires_at: datetime | None = None
        self.expiry_notice: bytes | None = None
        super().__init__(content, media_type=media_type, headers=headers)

    async def send_current(self, send, message):
        if self.stopped.is_set():
            raise StreamInterrupted()
        write_timeout = WRITE_TIMEOUT_SECONDS
        if self.expires_at is not None:
            remaining = (self.expires_at - datetime.now(UTC)).total_seconds()
            if remaining <= 0:
                raise StreamExpired()
            write_timeout = min(write_timeout, remaining)
        try:
            async with asyncio.timeout(write_timeout):
                await send(message)
        except TimeoutError:
            # An in-flight write may already have accepted bytes. Never retry it.
            raise StreamInterrupted() from None
        except OSError:
            raise ClientDisconnect() from None

    async def send_body(self, send, body=b"", *, more_body=True):
        await self.send_current(
            send, {"type": "http.response.body", "body": body, "more_body": more_body}
        )

    async def stream_response(self, send):
        async with aclosing(self.body_iterator) as chunks:
            await self.send_current(
                send,
                {
                    "type": "http.response.start",
                    "status": self.status_code,
                    "headers": self.raw_headers,
                },
            )
            try:
                while not self.stopped.is_set():
                    # Uvicorn waits for write capacity on an empty, non-final body event.
                    # Wait before the next DB review, without writing bytes on the wire.
                    await self.send_body(send)
                    if self.stopped.is_set():
                        return
                    chunk = await anext(chunks, None)
                    if chunk is None:
                        # Only an explicit terminal chunk can complete the response.
                        raise StreamInterrupted()
                    await self.send_body(send, chunk.body, more_body=not chunk.terminal)
                    if chunk.terminal:
                        return
            except StreamExpired:
                if self.expiry_notice is None:
                    raise
                self.expires_at = None
                await self.send_body(send, self.expiry_notice, more_body=False)

    async def __call__(self, scope, receive, send):
        if scope["app"].state.shutting_down:
            raise AppError(503, "service_unavailable", "Service is shutting down; retry later")
        delivery_scope = CancelScope()

        async def stream():
            with delivery_scope:
                await self.stream_response(send)

        async def watch():
            await self.listen_for_disconnect(receive)
            self.stopped.set()
            delivery_scope.cancel()

        listener = asyncio.create_task(watch())
        delivery = asyncio.create_task(stream())
        # The server can start lifespan shutdown before cancelled requests finish.
        deliveries = scope["app"].state.stream_deliveries
        deliveries.add(delivery)
        delivery.add_done_callback(deliveries.discard)
        try:
            done, _ = await asyncio.wait((listener, delivery), return_when=asyncio.FIRST_COMPLETED)
            if listener in done:
                listener.result()
            await asyncio.shield(delivery)
        finally:
            self.stopped.set()
            delivery_scope.cancel()
            listener.cancel()
            # Only cancel via the scope, so Starlette's non-abandoning worker
            # calls return before their iterator and temporary file are closed.
            with CancelScope(shield=True):
                await asyncio.shield(asyncio.gather(listener, delivery, return_exceptions=True))
