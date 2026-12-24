"""Compression, BREACH-safe CSRF tokens, and long-lived versioned static files."""
import re

from tests.conftest import csrf, csrf_from, login, make_user


def test_csrf_token_differs_on_every_page_but_still_works(client):
    make_user("me@example.com")
    login(client, "me@example.com")
    a, b = csrf(client, "/"), csrf(client, "/")
    assert a != b                                   # masked fresh each time (BREACH)
    r = client.post("/account/profile", data={"csrf_token": a, "display_name": "Me"}, follow_redirects=False)
    assert r.status_code == 303
    r = client.post("/account/profile", data={"csrf_token": a[:-2] + "00", "display_name": "Me"})
    assert r.status_code == 400
    r = client.post("/account/profile", data={"csrf_token": "", "display_name": "Me"})
    assert r.status_code == 400


def test_pre_login_token_is_masked_too(client):
    make_user("me@example.com")
    t1 = csrf_from(client.get("/login").text)
    t2 = csrf_from(client.get("/login").text)
    assert t1 != t2
    r = client.post("/login", data={"email": "me@example.com", "password": "Correct-Horse-9-Battery",
                                    "csrf_token": t1}, follow_redirects=False)
    assert r.status_code == 303


def test_pages_and_files_are_compressed(client):
    make_user("me@example.com")
    login(client, "me@example.com")
    r = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"
    assert r.headers["cache-control"] == "no-store"
    r = client.get("/static/style.css", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"
    assert "accept-encoding" in r.headers.get("vary", "").lower()


def test_static_links_are_versioned_and_cached_for_a_year(client):
    html = client.get("/login").text
    css = re.search(r'href="(/static/style\.css\?v=[0-9a-f]{10})"', html)
    js = re.search(r'src="(/static/app\.js\?v=[0-9a-f]{10})"', html)
    assert css and js
    r = client.get(css.group(1))
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"]
    assert "max-age=31536000" in r.headers["cache-control"]
    # Unversioned, or a stale version: the browser must check again.
    assert client.get("/static/style.css").headers["cache-control"] == "no-cache"
    assert client.get("/static/style.css?v=0000000000").headers["cache-control"] == "no-cache"
    # The service worker still never caches itself.
    assert client.get("/sw.js").headers["cache-control"] == "no-cache"


def test_icons_are_versioned_and_odd_paths_are_ignored(client):
    from app.web import asset_url, asset_version
    assert re.search(r'src="/static/icons/mark\.svg\?v=[0-9a-f]{10}"', client.get("/login").text)
    assert asset_version("../main.py") == "" and asset_version("nope.css") == ""
    assert asset_url("nope.css") == "/static/nope.css"
    assert client.get("/static/nope.css?v=abc").status_code == 404
