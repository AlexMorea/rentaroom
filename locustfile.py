"""
Load test: a realistic mix of visitors (docs/scaling_runbook.md, section 7).

    pip install locust
    locust -f locustfile.py -H https://<a copy of the site> --headless -u 100 -r 20 -t 2m

Run it against a copy of the site, not the live one: it is meant to find
the point where pages slow down. Advert addresses come from the site's
sitemap. Set LOCUST_SESSIONS to a comma-separated list of session cookie
values to have some visitors signed in.
"""
import os
import random
import re

from locust import HttpUser, between, events, task  # pyright: ignore[reportMissingImports]

# Scripts' default user agents are refused by BlockedBotMiddleware.
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 14; SM-A155F) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36",
    "Accept-Encoding": "gzip",
}
PLACES = ["mamelodi", "soshanguve", "hatfield", "sunnyside", "tembisa", "soweto", "pretoria", "centurion"]
TYPES = ["Single+Room", "Bachelor+Flat", "Backroom", "Garden+Cottage"]
SESSIONS = [s for s in os.environ.get("LOCUST_SESSIONS", "").split(",") if s]
ROOM_PATHS: list[str] = []


@events.test_start.add_listener
def load_room_paths(environment, **_kwargs):
    import requests

    sitemap = requests.get(f"{environment.host}/sitemap.xml", headers=HEADERS, timeout=30).text
    ROOM_PATHS.extend(re.findall(r"<loc>https?://[^/]+(/rooms/\d+/)</loc>", sitemap))


class Visitor(HttpUser):
    wait_time = between(3, 10)

    def on_start(self):
        if SESSIONS and random.random() < 0.2:
            self.client.cookies.set("sessionid", random.choice(SESSIONS))

    def get(self, url, name=None):
        with self.client.get(url, headers=HEADERS, name=name or url, allow_redirects=False,
                             catch_response=True) as response:
            if response.status_code >= 400:
                response.failure(f"HTTP {response.status_code}")

    @task(3)
    def home(self):
        self.get("/")

    @task(4)
    def browse(self):
        self.get(f"/rooms/?page={random.choice([1, 1, 1, 2, 3, 5])}", name="/rooms/?page=N")

    @task(2)
    def search(self):
        self.get(f"/rooms/?q={random.choice(PLACES)}", name="/rooms/?q=place")

    @task(1)
    def filtered(self):
        self.get(f"/rooms/?location=Pretoria&type={random.choice(TYPES)}", name="/rooms/?location&type")

    @task(1)
    def suggest(self):
        self.get(f"/rooms/suggest/?q={random.choice(PLACES)[:3]}", name="/rooms/suggest/")

    @task(6)
    def room(self):
        if ROOM_PATHS:
            self.get(random.choice(ROOM_PATHS), name="/rooms/<id>/")

    @task(1)
    def guest_houses(self):
        self.get("/stays/")
