"""
Atomic, cache-backed attempt counters.

The views used `attempts = cache.get(key); cache.set(key, attempts + 1)`.
Under concurrency two requests read the same value and both write
`n + 1`, so a burst of parallel requests (exactly what a bot sends) was
only counted once. cache.add() + cache.incr() is atomic in Redis and in
Django's local-memory cache.

Fails open: if the cache is unreachable (django-redis with
IGNORE_EXCEPTIONS returns None), nobody gets locked out because of it.
"""
from django.core.cache import cache


def count(key: str) -> int:
    return int(cache.get(key) or 0)


def incr(key: str, window_seconds: int) -> int:
    """Counts one attempt in a fixed window starting at the first attempt.
    Returns the new count."""
    if cache.add(key, 1, timeout=window_seconds):
        return 1
    try:
        value = cache.incr(key)
    except ValueError:
        # Expired between add() and incr().
        cache.set(key, 1, timeout=window_seconds)
        return 1
    return int(value or 0)


def over_limit(key: str, limit: int) -> bool:
    return count(key) >= limit


def hit(key: str, limit: int, window_seconds: int) -> bool:
    """Counts one attempt; True if this attempt is over `limit`."""
    return incr(key, window_seconds) > limit


def limit_posts(prefix: str, limit: int, window_seconds: int):
    """View decorator: answers 429 once one network has POSTed more than
    `limit` times in the window. Used for endpoints with no limit of
    their own, like the Django admin login."""
    from functools import wraps

    from django.http import HttpResponse

    from utils.net import client_ip

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if request.method == "POST" and hit(f"{prefix}:{client_ip(request)}", limit, window_seconds):
                return HttpResponse(
                    "Too many attempts. Please wait a few minutes and try again.",
                    status=429,
                    content_type="text/plain",
                    headers={"Retry-After": str(window_seconds)},
                )
            return view(request, *args, **kwargs)

        return wrapped

    return decorator
