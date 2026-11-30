"""
A small, bounded background executor for slow network calls (Brevo
email, Web Push, WhatsApp) so they never run inside the request.

Why not one thread per call (what room_detail used to do): every new
thread opens its own Postgres connection, so a burst of traffic became
a burst of new database connections - the fastest way to hit Render's
connection limit. Here a fixed number of threads per gunicorn worker
handle all of it, and each closes its DB connection after every task.

Why not Celery: no broker/worker is deployed yet. When one is, the
calls below are the only place that needs to change.

Behaviour:
- Work is queued after the current transaction commits, so an email
  about a row that gets rolled back is never sent.
- The queue is capped (BACKGROUND_MAX_PENDING). If a provider is down
  and the queue fills, new work is dropped with an error log instead of
  eating the worker's memory.
- BACKGROUND_TASKS_ENABLED=False (the default under tests) runs the
  work inline, exactly like before, so tests and callers that catch
  send errors keep working unchanged.
"""
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from django.db import connections, transaction

logger = logging.getLogger(__name__)

_executor: ThreadPoolExecutor | None = None
_executor_pid: int | None = None
_executor_lock = threading.Lock()
_pending = 0
_pending_lock = threading.Lock()


def enabled() -> bool:
    return bool(getattr(settings, "BACKGROUND_TASKS_ENABLED", True))


def _get_executor() -> ThreadPoolExecutor:
    """One pool per process. Re-created after a fork (gunicorn --preload
    forks workers from a master that may have touched this module), since
    threads don't survive fork()."""
    global _executor, _executor_pid
    pid = os.getpid()
    if _executor is None or _executor_pid != pid:
        with _executor_lock:
            if _executor is None or _executor_pid != pid:
                _executor = ThreadPoolExecutor(
                    max_workers=getattr(settings, "BACKGROUND_MAX_WORKERS", 4),
                    thread_name_prefix="r4y-bg",
                )
                _executor_pid = pid
    return _executor


def _run(fn, args, kwargs):
    global _pending
    try:
        fn(*args, **kwargs)
    except Exception:  # noqa: BLE001 - a background failure must never surface anywhere else
        logger.exception("Background task %s failed", getattr(fn, "__qualname__", fn))
    finally:
        with _pending_lock:
            _pending -= 1
        # Pool threads live as long as the process, and CONN_MAX_AGE is
        # only enforced around requests - close anything this task opened.
        connections.close_all()


def _enqueue(fn, args, kwargs):
    global _pending
    with _pending_lock:
        limit = getattr(settings, "BACKGROUND_MAX_PENDING", 1000)
        if _pending >= limit:
            logger.error(
                "Background queue full (%s pending) - dropping %s",
                _pending, getattr(fn, "__qualname__", fn),
            )
            return
        _pending += 1
    try:
        _get_executor().submit(_run, fn, args, kwargs)
    except RuntimeError:
        # Interpreter shutting down - last chance, run it here.
        with _pending_lock:
            _pending -= 1
        try:
            fn(*args, **kwargs)
        except Exception:  # noqa: BLE001
            logger.exception("Background task %s failed during shutdown", getattr(fn, "__qualname__", fn))


def submit(fn, *args, **kwargs) -> None:
    """Run fn(*args, **kwargs) off the request thread, after commit.
    Inline (and raising, like a normal call) when background tasks are
    disabled."""
    if not enabled():
        fn(*args, **kwargs)
        return
    transaction.on_commit(lambda: _enqueue(fn, args, kwargs))


def pending_count() -> int:
    return _pending
