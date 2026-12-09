"""Optional bounded event sink, absent on regular JSON requests."""

from queue import Full


def notify(request, phase):
    queue = getattr(request.state, "stream_events", None)
    if queue is not None:
        try:
            queue.put_nowait(("stage", {"phase": phase}))
        except Full:
            # Progress is best-effort. A disconnected client cannot fail durable work.
            pass
