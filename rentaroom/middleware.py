"""
SEO and domain canonicalization middleware for Rooms4You.
Ensures all traffic is redirected to the canonical www domain.
"""
from django.http import HttpResponsePermanentRedirect
from django.conf import settings


class WWWRedirectMiddleware:
    """
    Redirect all non-www traffic to www version of the domain.
    
    This establishes a single canonical URL structure for SEO:
    - http://rooms4you.co.za → https://www.rooms4you.co.za
    - https://rooms4you.co.za → https://www.rooms4you.co.za
    - http://www.rooms4you.co.za → https://www.rooms4you.co.za
    
    Django's sitemap, robots.txt, and canonical tags all reference
    https://www.rooms4you.co.za/ as the single source of truth.
    
    This middleware is skipped in development (DEBUG=True) to avoid
    issues with localhost testing.
    """
    
    def __init__(self, get_response):
        self.get_response = get_response
        self.canonical_domain = "www.rooms4you.co.za"
    
    def __call__(self, request):
        # Skip redirect in development
        if settings.DEBUG:
            return self.get_response(request)
        
        host = request.get_host().lower()
        
        # If request is already to www version, continue normally
        if host == self.canonical_domain or host == self.canonical_domain + ":443":
            return self.get_response(request)
        
        # Don't redirect non-production domains (localhost, 127.0.0.1, *.onrender.com in non-www form,
        # testserver is Django's default test-client host)
        if host in ["127.0.0.1", "localhost", "testserver"] or "onrender.com" in host:
            return self.get_response(request)
        
        # Redirect to www version with HTTPS
        new_url = f"https://{self.canonical_domain}{request.get_full_path()}"
        return HttpResponsePermanentRedirect(new_url)


class HealthCheckMiddleware:
    """
    GET /healthz -> 200 "ok", for Render's health check (Settings -> Health
    Check Path). Placed first in MIDDLEWARE and answered before anything
    else runs, so the host check, HTTPS/www redirects and sessions can't
    make the probe fail (a 301/400 there gets a healthy instance marked
    unhealthy and restarted).

    Deliberately doesn't touch the database by default: if Postgres is
    down, restarting web instances doesn't fix it and only adds a
    reconnect storm. /healthz?db=1 also runs SELECT 1, for uptime
    monitors that should page someone when the database is unreachable.
    """

    PATH = "/healthz"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info.rstrip("/") != self.PATH:
            return self.get_response(request)

        from django.http import HttpResponse

        if request.GET.get("db") == "1":
            from django.db import connection

            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT 1")
            except Exception:  # noqa: BLE001 - report, don't raise
                return HttpResponse("db unavailable", status=503, content_type="text/plain")

        response = HttpResponse("ok", content_type="text/plain")
        response["Cache-Control"] = "no-store"
        return response
