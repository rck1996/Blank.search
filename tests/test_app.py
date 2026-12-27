import json
import sqlite3
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
import sys

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app as app_module  # noqa: E402

ORIGINAL_FETCH_WEB = app_module.fetch_web
ORIGINAL_SEARXNG_AVAILABLE = app_module._searxng_available


@pytest.fixture()
def blank(tmp_path, monkeypatch):
    db_path = tmp_path / "index.db"
    monkeypatch.setenv("BLANK_DB_PATH", str(db_path))
    monkeypatch.delenv("BLANK_ALLOW_PRIVATE_FETCH", raising=False)
    state = {"results": [], "error": None, "calls": []}

    async def fake_fetch_web(q, category, pageno=1):
        state["calls"].append({"q": q, "category": category, "pageno": pageno})
        if state["error"] is not None:
            raise state["error"]
        results = [
            dict(item)
            for item in state["results"]
            if urlsplit(item["url"]).scheme in {"http", "https"}
        ]
        return app_module.WebPage(results, bool(results))

    async def fake_available():
        return True

    monkeypatch.setattr(app_module, "fetch_web", fake_fetch_web)
    monkeypatch.setattr(app_module, "_searxng_available", fake_available)
    with TestClient(app_module.app) as client:
        yield client, state, db_path


def add_page(client, url, title, content):
    response = client.post("/index", json={"url": url, "title": title, "content": content})
    assert response.status_code == 200, response.text
    return response


@contextmanager
def run_server(handler_cls):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_home_and_status(blank):
    client, _, _ = blank
    home = client.get("/")
    assert home.status_code == 200
    assert "blank." in home.text
    assert 'rel="manifest" href="/static/manifest.webmanifest"' in home.text
    manifest = client.get("/static/manifest.webmanifest").json()
    assert (manifest["id"], manifest["start_url"], manifest["display"]) == ("/", "/", "standalone")
    for icon in manifest["icons"]:
        image = client.get(icon["src"])
        assert image.status_code == 200
        assert image.headers["content-type"] == "image/png"
        width = int.from_bytes(image.content[16:20], byteorder="big")
        height = int.from_bytes(image.content[20:24], byteorder="big")
        assert icon["sizes"] == f"{width}x{height}"
    assert home.headers["x-content-type-options"] == "nosniff"
    assert home.headers["x-frame-options"] == "DENY"
    assert home.headers["referrer-policy"] == "no-referrer"

    status = client.get("/status").json()
    assert status["app"] == "blank. search"
    assert status["version"] == app_module.APP_VERSION
    assert status["indexed"] == 0
    assert status["searxng"] is True
    assert status["categories"] == ["general", "images", "news", "it", "local"]


def test_local_index_search_diacritics_prefix_and_upsert(blank):
    client, state, _ = blank
    add_page(client, "https://example.com/cancion", "Canci\u00f3n bonita", "Una canci\u00f3n sobre el mar y la arena.")
    add_page(client, "https://example.com/python", "Python guide", "Learn fastapi and more things.")

    def local(query):
        response = client.get("/search", params={"q": query, "category": "local"})
        assert response.status_code == 200
        return response.json()

    for query in ("cancion", "canci", "CANCION", "canci\u00f3n"):
        data = local(query)
        assert [item["url"] for item in data["results"]] == ["https://example.com/cancion"], query
        assert data["results"][0]["source"] == "local"
        assert data["results"][0]["title"] == "Canci\u00f3n bonita"
        assert data["warning"] is None
        assert data["has_more"] is False

    assert local("zzz")["results"] == []
    assert state["calls"] == []  # local never touches SearXNG

    # Upsert replaces the page instead of duplicating it.
    add_page(client, "https://example.com/cancion", "Canci\u00f3n actualizada", "Texto nuevo con jilguero.")
    documents = client.get("/documents").json()
    assert documents["total"] == 2
    assert local("jilguero")["results"][0]["title"] == "Canci\u00f3n actualizada"
    assert local("arena")["results"] == []


def test_local_ranking_and_all_terms_first(blank):
    client, _, _ = blank
    add_page(client, "https://example.com/body", "Generic page", "alpha beta in the body only")
    add_page(client, "https://example.com/title", "Alpha beta headline", "unrelated text here")
    add_page(client, "https://example.com/partial", "Only alpha", "alpha appears once")

    results = client.get("/search", params={"q": "alpha beta", "category": "local"}).json()["results"]
    urls = [item["url"] for item in results]
    assert urls[0] == "https://example.com/title"  # title match weighs more
    assert set(urls) == {
        "https://example.com/body",
        "https://example.com/title",
        "https://example.com/partial",
    }  # partial match still present as fallback


def test_general_merges_dedupes_and_paginates(blank):
    client, state, _ = blank
    add_page(client, "https://example.com/a/", "Local A", "alpha local result")
    state["results"] = [
        {"url": "https://example.com/a", "title": "Web duplicate", "content": "dup", "source": "web"},
        {"url": "https://other.org/b", "title": "Other", "content": "other", "source": "web"},
        {"url": "ftp://bad.example/x", "title": "Bad scheme", "content": "", "source": "web"},
    ]

    data = client.get("/search", params={"q": "alpha", "category": "general"}).json()
    assert data["warning"] is None
    assert data["page"] == 1
    assert data["has_more"] is True
    assert [r["url"] for r in data["results"]] == ["https://example.com/a/", "https://other.org/b"]
    assert data["results"][0]["source"] == "local"
    assert state["calls"][-1] == {"q": "alpha", "category": "general", "pageno": 1}

    state["results"] = [{"url": "https://other.org/c", "title": "Page two", "content": "more", "source": "web"}]
    page_two = client.get("/search", params={"q": "alpha", "category": "general", "page": 2}).json()
    assert page_two["page"] == 2
    assert [r["url"] for r in page_two["results"]] == ["https://other.org/c"]  # local only on page 1
    assert state["calls"][-1] == {"q": "alpha", "category": "general", "pageno": 2}

    last_page = client.get("/search", params={"q": "alpha", "category": "general", "page": 10}).json()
    assert last_page["results"]
    assert last_page["has_more"] is False

    calls_before = len(state["calls"])
    state["error"] = app_module.SearxngError("down")
    local_only = client.get("/search", params={"q": "alpha", "category": "local"}).json()
    assert local_only["warning"] is None
    assert [r["url"] for r in local_only["results"]] == ["https://example.com/a/"]
    assert local_only["has_more"] is False
    assert len(state["calls"]) == calls_before

    state["error"] = None
    state["results"] = []
    empty = client.get("/search", params={"q": "alpha", "category": "general", "page": 3}).json()
    assert empty["results"] == []
    assert empty["has_more"] is False


def test_search_warns_when_searxng_is_down(blank):
    client, state, _ = blank
    add_page(client, "https://example.com/local", "Local hit", "alpha local")
    state["error"] = app_module.SearxngError("connection refused")

    general = client.get("/search", params={"q": "alpha", "category": "general"}).json()
    assert general["warning"] == "Web search unavailable. Check SearXNG."
    assert [r["source"] for r in general["results"]] == ["local"]
    assert general["has_more"] is False

    images = client.get("/search", params={"q": "alpha", "category": "images"}).json()
    assert images["warning"] == "Web search unavailable. Check SearXNG."
    assert images["results"] == []
    assert images["has_more"] is False


def test_search_and_index_validation(blank):
    client, _, _ = blank
    assert client.get("/search", params={"q": "x", "category": "bogus"}).status_code == 400
    assert client.get("/search", params={"q": "x", "category": "bogus"}).json()["detail"] == "Invalid category"
    assert client.get("/search", params={"q": "   "}).status_code == 400
    assert client.get("/search", params={"q": "x", "page": 0}).status_code == 422
    assert client.get("/search", params={"q": "x", "page": 11}).status_code == 422
    assert client.get("/search", params={"q": "x" * 301}).status_code == 422
    assert client.get("/search").status_code == 422

    bad_pages = [
        {"url": "not-a-url", "title": "T", "content": "C"},
        {"url": "https://example.com", "title": "", "content": "C"},
        {"url": "https://example.com", "title": "T", "content": ""},
        {"url": "https://example.com", "title": "T" * 501, "content": "C"},
        {"url": "https://example.com", "title": "T", "content": "C" * (app_module.MAX_CONTENT + 1)},
    ]
    for payload in bad_pages:
        assert client.post("/index", json=payload).status_code == 422, payload

    assert client.post("/fetch", json={"url": "ftp://example.com/a"}).status_code == 422


def test_documents_listing_and_delete(blank):
    client, _, _ = blank
    add_page(client, "https://example.com/one", "First page", "exclusive uno content " * 30)
    add_page(client, "https://example.com/two", "Second page", "unique dos content")
    assert client.get("/search", params={"q": "exclusive", "category": "local"}).json()["results"]

    docs = client.get("/documents").json()
    assert docs["total"] == 2
    assert [item["title"] for item in docs["items"]] == ["Second page", "First page"]
    first = docs["items"][1]
    assert first["url"] == "https://example.com/one"
    assert first["indexed_at"]
    assert first["chars"] == len("exclusive uno content " * 30)
    assert " ".join(first["excerpt"].split()) == first["excerpt"]
    assert len(first["excerpt"]) <= 180

    limited = client.get("/documents", params={"limit": 1, "offset": 1}).json()
    assert limited["total"] == 2
    assert [item["title"] for item in limited["items"]] == ["First page"]
    assert client.get("/documents", params={"limit": 0}).status_code == 422

    deleted = client.delete("/index", params={"url": "https://example.com/one"}).json()
    assert deleted == {"deleted": True, "url": "https://example.com/one"}
    again = client.delete("/index", params={"url": "https://example.com/one"}).json()
    assert again["deleted"] is False
    assert client.get("/documents").json()["total"] == 1
    assert client.get("/search", params={"q": "exclusive", "category": "local"}).json()["results"] == []
    assert client.delete("/index").status_code == 422


def test_legacy_database_is_migrated(blank):
    client, state, db_path = blank
    con = sqlite3.connect(db_path)
    con.execute("CREATE VIRTUAL TABLE pages USING fts5(url UNINDEXED, title, content)")
    con.execute(
        "INSERT INTO pages VALUES (?, ?, ?)",
        ("https://legacy.example/cancion", "Canci\u00f3n antigua", "Una canci\u00f3n guardada antes de la mejora."),
    )
    con.commit()
    con.close()

    data = client.get("/search", params={"q": "cancion", "category": "local"}).json()
    assert [r["url"] for r in data["results"]] == ["https://legacy.example/cancion"]

    docs = client.get("/documents").json()
    assert docs["total"] == 1
    assert docs["items"][0]["indexed_at"]

    con = sqlite3.connect(db_path)
    schema = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='pages'").fetchone()[0]
    con.close()
    assert "remove_diacritics" in schema
    assert "prefix='2 3'" in schema

    add_page(client, "https://new.example/page", "New page", "indexed after migration")
    assert client.get("/documents").json()["total"] == 2


def test_extract_readable_strips_chrome_and_dedupes():
    html = """<!doctype html><html><head><title>  Mi   art\u00edculo </title>
    <script>alert('x')</script><style>.a{color:red}</style>
    <meta name="description" content="Resumen corto">
    </head><body><header><h1>Hola Mundo</h1></header>
    <nav><a href="/x">Men\u00fa de navegaci\u00f3n</a></nav>
    <main><p>Primer p\u00e1rrafo con <b>negrita</b> y &amp; entidad.</p>
    <p>Primer p\u00e1rrafo con <b>negrita</b> y &amp; entidad.</p>
    <ul><li>Uno</li><li>Dos</li></ul></main>
    <footer>Pie de p\u00e1gina</footer></body></html>"""
    title, text = app_module.extract_readable(html)
    assert title == "Mi art\u00edculo"
    lines = text.splitlines()
    assert lines[0] == "Resumen corto"
    assert "Hola Mundo" in lines
    assert "Primer p\u00e1rrafo con negrita y & entidad." in lines
    assert text.count("Primer p\u00e1rrafo") == 1
    assert "Uno" in lines and "Dos" in lines
    for excluded in ("Men\u00fa", "Pie de p\u00e1gina", "alert", "color:red"):
        assert excluded not in text

    fallback_title, fallback_text = app_module.extract_readable("<h1>Solo H1</h1><p>Texto</p>")
    assert fallback_title == "Solo H1"
    assert "Texto" in fallback_text


def test_fetch_endpoint_follows_redirects_and_indexes(blank, monkeypatch):
    client, _, _ = blank
    routes = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = urlsplit(self.path).path
            if path not in routes:
                self.send_error(404)
                return
            status, headers, body = routes[path]
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    routes["/page"] = (
        200,
        {"Content-Type": "text/html; charset=utf-8"},
        (
            "<html><head><title>P\u00e1gina de prueba</title></head><body><nav>men\u00fa</nav>"
            "<article><p>Contenido sobre xilofono y astronom\u00eda.</p></article></body></html>"
        ).encode("utf-8"),
    )
    routes["/redirect"] = (302, {"Location": "/page"}, b"")
    routes["/image"] = (200, {"Content-Type": "image/png"}, b"\x89PNG\r\n\x1a\n")
    routes["/empty"] = (200, {"Content-Type": "text/html"}, b"<html><body><script>only()</script></body></html>")
    routes["/plain"] = (
        200,
        {"Content-Type": "text/plain; charset=utf-8"},
        "primera linea\nestercero xilofono".encode("utf-8"),
    )
    routes["/loop"] = (302, {"Location": "/loop"}, b"")

    with run_server(Handler) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setenv("BLANK_ALLOW_PRIVATE_FETCH", "1")

        fetched = client.post("/fetch", json={"url": f"{base}/redirect"})
        assert fetched.status_code == 200, fetched.text
        data = fetched.json()
        assert data["indexed"] is True
        assert data["url"] == f"{base}/page"  # final URL after redirect
        assert data["title"] == "P\u00e1gina de prueba"
        assert data["chars"] > 0
        assert data["indexed_at"]

        results = client.get("/search", params={"q": "xilofono", "category": "local"}).json()["results"]
        assert results[0]["title"] == "P\u00e1gina de prueba"
        assert "xilofono" in results[0]["content"]

        plain = client.post("/fetch", json={"url": f"{base}/plain"})
        assert plain.status_code == 200, plain.text
        assert plain.json()["title"] == "127.0.0.1"
        results = client.get("/search", params={"q": "estercero", "category": "local"}).json()["results"]
        assert results and results[0]["url"] == f"{base}/plain"

        assert client.post("/fetch", json={"url": f"{base}/image"}).status_code == 415
        assert client.post("/fetch", json={"url": f"{base}/empty"}).status_code == 422
        assert client.post("/fetch", json={"url": f"{base}/loop"}).status_code == 400
        assert client.post("/fetch", json={"url": f"{base}/missing"}).status_code == 502
        assert client.get("/documents").json()["total"] == 2


def test_fetch_blocks_private_addresses_by_default(blank):
    client, _, _ = blank
    for url in ("http://127.0.0.1:9/", "http://localhost/", "http://[::1]/"):
        response = client.post("/fetch", json={"url": url})
        assert response.status_code == 400, url
        assert "private or local" in response.json()["detail"]


def test_search_over_real_http_with_fake_searxng(blank, monkeypatch):
    client, state, _ = blank
    monkeypatch.setattr(app_module, "fetch_web", ORIGINAL_FETCH_WEB)
    monkeypatch.setattr(app_module, "_searxng_available", ORIGINAL_SEARXNG_AVAILABLE)

    seen = []
    payload = {
        "results": [
            {
                "url": "https://news.example/a?utm_source=ad&fbclid=123",
                "title": "Noticia   uno",
                "content": "resumen  uno",
                "publishedDate": "2026-12-25T10:00:00Z",
                "thumbnail_src": "https://img.example/a.jpg?size=64&utm_medium=referral",
            },
            {"url": "https://news.example/b", "title": "", "content": "sin titulo"},
            {"url": "javascript:alert(1)", "title": "bad", "content": "bad"},
            {
                "url": "https://news.example/c",
                "title": "Third",
                "content": "tres",
                "thumbnail_src": "https://a.doubleclick.net/t.jpg",
            },
            {"url": "https://news.example/promoted", "is_sponsored": True},
            {"url": "https://a.doubleclick.net/redirect"},
            {"url": "https://www.google.cl/aclk?some=ad"},
            {"url": "https://news.example/file?X-Amz-Signature=xyz&utm_source=keep"},
            {"url": "https://news.example/article?tag=a%20b&tag=c%2Bd&gclid=123#top"},
        ]
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            parts = urlsplit(self.path)
            seen.append(self.path)
            if parts.path == "/healthz":
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")
                return
            if parts.path == "/search":
                if "q=boom" in parts.query:
                    self.send_response(500)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                result_page = {"results": [payload["results"][4]]} if "pageno=4" in parts.query else payload
                body = json.dumps(result_page).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_error(404)

    with run_server(Handler) as server:
        monkeypatch.setenv("SEARXNG_URL", f"http://127.0.0.1:{server.server_port}")

        response = client.get("/search", params={"q": "hola mundo", "category": "images", "page": 2})
        assert response.status_code == 200
        data = response.json()
        assert data["warning"] is None
        assert data["page"] == 2
        assert data["has_more"] is True
        assert [r["url"] for r in data["results"]] == [
            "https://news.example/a",
            "https://news.example/b",
            "https://news.example/c",
            "https://news.example/file?X-Amz-Signature=xyz&utm_source=keep",
            "https://news.example/article?tag=a%20b&tag=c%2Bd#top",
        ]
        first, second, third = data["results"][:3]
        assert first["title"] == "Noticia uno"
        assert first["content"] == "resumen uno"
        assert first["thumbnail"] == "https://img.example/a.jpg?size=64"
        assert first["published_at"] == "2026-12-25T10:00:00Z"
        assert second["title"] == "https://news.example/b"
        assert "thumbnail" not in third

        search_request = [item for item in seen if item.startswith("/search")][-1]
        query = parse_qs(urlsplit(search_request).query)
        assert query["q"] == ["hola mundo"]
        assert query["format"] == ["json"]
        assert query["categories"] == ["images"]
        assert query["pageno"] == ["2"]

        only_ads = client.get("/search", params={"q": "test", "page": 4}).json()
        assert only_ads["results"] == []
        assert only_ads["has_more"] is True

        status = client.get("/status").json()
        assert status["searxng"] is True
        assert "/healthz" in seen

        failed = client.get("/search", params={"q": "boom", "category": "general"})
        assert failed.status_code == 200
        assert failed.json() == {
            "results": [],
            "warning": "Web search unavailable. Check SearXNG.",
            "page": 1,
            "has_more": False,
        }
