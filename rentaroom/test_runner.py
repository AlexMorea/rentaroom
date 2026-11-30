"""Test runner that starts every test with an empty cache.

The app caches by user and room id (rate-limit counters, "code sent"
limits, per-user room lists, the search vocabulary). The database is rolled
back after each test but the cache is not, and the next test gets the same
ids again - so a test could be blocked by, or be served, something an
earlier test left behind. Which test ran earlier depends on the order, which
differs between a serial run, `--parallel` and `--shuffle`, so failures came
and went with the order.

Clearing in the result's startTest covers both modes: a serial run uses the
TextTestResult, and each `--parallel` worker process its RemoteTestResult.
"""

from unittest import TextTestResult

from django.core.cache import caches
from django.core.cache.backends.locmem import LocMemCache
from django.test.runner import (
    DiscoverRunner,
    ParallelTestSuite,
    RemoteTestResult,
    RemoteTestRunner,
)


def clear_local_caches():
    # Only in-memory caches: with REDIS_URL set, clear() would flush that
    # Redis, which may not belong to the tests.
    for cache in caches.all():
        if isinstance(cache, LocMemCache):
            cache.clear()


class _FreshCacheMixin:
    def startTest(self, test):
        clear_local_caches()
        super().startTest(test)  # pyright: ignore[reportAttributeAccessIssue]


class FreshCacheTextTestResult(_FreshCacheMixin, TextTestResult):
    pass


class FreshCacheRemoteTestResult(_FreshCacheMixin, RemoteTestResult):
    pass


class FreshCacheRemoteTestRunner(RemoteTestRunner):
    resultclass = FreshCacheRemoteTestResult


class FreshCacheParallelTestSuite(ParallelTestSuite):
    runner_class = FreshCacheRemoteTestRunner


class FreshCacheTestRunner(DiscoverRunner):
    parallel_test_suite = FreshCacheParallelTestSuite

    def get_resultclass(self):
        base = super().get_resultclass()  # set for --debug-sql / --pdb
        if base is None:
            return FreshCacheTextTestResult
        return type(f"FreshCache{base.__name__}", (_FreshCacheMixin, base), {})
