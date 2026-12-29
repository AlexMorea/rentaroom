from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.sitemaps.views import sitemap
from django.urls import include, path
from django.views.decorators.cache import cache_page

from listings import views as listings_views
from listings.sitemaps import RoomSitemap, StaticViewSitemap
from utils.ratelimit import limit_posts

# The admin login had no attempt limit at all, and /admin/ is the first
# URL every bot tries. 10 POSTs per network per 15 minutes.
admin.site.login = limit_posts("admin_login", 10, 900)(admin.site.login)

sitemaps = {
    "rooms": RoomSitemap,
    "static": StaticViewSitemap,
}

urlpatterns = [
    path("admin/", admin.site.urls),
    path("service-worker.js", listings_views.service_worker_view, name="service_worker"),
    path("robots.txt", listings_views.robots_txt, name="robots_txt"),
    path(".well-known/assetlinks.json", listings_views.assetlinks_json, name="assetlinks_json"),
    # Built from every live advert (about 0.3 s at 5,000 adverts) and read
    # mostly by search-engine bots, so it's kept for an hour.
    path("sitemap.xml", cache_page(60 * 60)(sitemap), {"sitemaps": sitemaps}, name="sitemap"),
    path("", include("listings.urls")),
    path("accounts/", include("accounts.urls")),
    path("services/", include("services.urls")),
    path("trust/", include("trust.urls")),
    path("placements/", include("placements.urls")),
    path("stays/", include("stays.urls")),
    path("billing/", include("billing.urls")),
]

if settings.DEBUG:
    urlpatterns += static(
        settings.MEDIA_URL,
        document_root=settings.MEDIA_ROOT
    )
