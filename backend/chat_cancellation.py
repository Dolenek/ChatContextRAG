"""Cooperative cancellation local to one streaming worker."""
from contextlib import contextmanager
from contextvars import ContextVar

_cancelled = ContextVar("chat_cancelled", default=None)


class ChatStreamCancelled(RuntimeError):
    pass


@contextmanager
def stream_cancellation(event):
    token = _cancelled.set(event)
    try:
        yield
    finally:
        _cancelled.reset(token)


def check_cancelled():
    event = _cancelled.get()
    if event is not None and event.is_set():
        raise ChatStreamCancelled("Chat stream was disconnected.")
