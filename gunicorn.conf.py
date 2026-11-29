"""
Gunicorn settings for Render. Gunicorn reads ./gunicorn.conf.py on its
own, so this applies to the existing start command
(`gunicorn rentaroom.wsgi:application`) with no dashboard change.
GUNICORN_CMD_ARGS and command-line flags still win over anything here.

Why these values (see docs/scaling_runbook.md for sizing per plan):

- gthread workers: the old default was ONE sync worker, i.e. one request
  at a time per instance. A single slow request (a photo upload, a slow
  third-party call) froze the whole site for everyone behind it. Threads
  let each worker keep serving while some requests wait on I/O.
- workers x threads = requests handled at once. Each worker is a full
  Django process (~120-180 MB), so the worker count is bounded by RAM,
  not CPU. Never derive it from multiprocessing.cpu_count(): inside a
  container that reports the HOST's cores and would spawn enough workers
  to run the instance out of memory.
- Each thread holds at most one Postgres connection (CONN_MAX_AGE), so
  instances x workers x threads (+ ~4 background threads per worker)
  must stay under the database's connection limit.
"""
import os
import sys
import threading
import traceback


def _int_env(*names, default):
    for name in names:
        value = os.environ.get(name, "").strip()
        if value.isdigit() and int(value) > 0:
            return int(value)
    return default


bind = f"0.0.0.0:{os.environ.get('PORT', '10000')}"

# 2 x 4 = 8 concurrent requests per instance fits Render's 512 MB plans.
# On Standard (2 GB) use GUNICORN_WORKERS=3-4; on Pro (4 GB) 6-8.
workers = _int_env("GUNICORN_WORKERS", "WEB_CONCURRENCY", default=2)
worker_class = "gthread"
threads = _int_env("GUNICORN_THREADS", default=4)

# With threaded (gthread) workers this is NOT a per-request limit: it's
# how long a worker's main loop may go silent (e.g. stuck in C code)
# before gunicorn kills and replaces it. Slow requests just occupy one
# thread; they're bounded where they wait instead - DB statement_timeout
# (15s), Brevo/WhatsApp/Google HTTP timeouts, Cloudinary upload timeout.
# (Under the old single sync worker, the 30s default killed photo
# uploads mid-way - that's what --timeout 120 was working around.)
timeout = _int_env("GUNICORN_TIMEOUT", default=60)
graceful_timeout = 30
keepalive = 5

# Restart each worker after ~1000 requests (jittered so they don't all
# restart together): caps the damage of any slow memory leak.
max_requests = _int_env("GUNICORN_MAX_REQUESTS", default=1000)
max_requests_jitter = 200

# Import Django once in the master and fork: faster restarts and shared
# memory between workers. Safe here - nothing opens a DB connection or
# starts a thread at import time (the scheduler and background pool
# start lazily inside each worker).
preload_app = True

# Requests wait here (instead of being refused) while all threads are
# busy - a spike queues briefly rather than erroring.
backlog = 2048

# Heartbeat files on tmpfs: on a container's disk, a slow fsync can make
# gunicorn think a healthy worker is hung and kill it.
if os.path.isdir("/dev/shm"):
    worker_tmp_dir = "/dev/shm"

accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("GUNICORN_LOG_LEVEL", "info")
# %(L)s = request time in seconds, to spot slow endpoints in Render's logs.
access_log_format = '%(h)s "%(r)s" %(s)s %(b)s %(L)ss "%(f)s" "%(a)s"'


def worker_abort(worker):
    """Runs when gunicorn kills a worker whose main loop went silent for
    longer than `timeout`. Logs what every thread was doing, so a freeze
    can be diagnosed from the logs instead of guessed at."""
    frames = sys._current_frames()
    dump = []
    for thread in threading.enumerate():
        frame = frames.get(thread.ident) if thread.ident is not None else None
        if frame is not None:
            dump.append(f"--- {thread.name} ---\n" + "".join(traceback.format_stack(frame)))
    worker.log.error("Worker %s timed out. Thread stacks:\n%s", worker.pid, "\n".join(dump))
