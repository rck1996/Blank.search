"""blank. search — personal, local-first search backend."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import socket
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import SplitResult, unquote_plus, urljoin, urlsplit, urlunsplit

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, HttpUrl

APP_VERSION = "0.2.4"
ROOT = Path(__file__).resolve().parent
CATEGORIES = ("general", "images", "news", "it", "local")
LOCAL_RESULT_LIMIT = 20
MAX_QUERY_TERMS = 16
MAX_TITLE = 500
MAX_CONTENT = 500_000
MAX_FETCH_BYTES = 2_000_000
FETCH_MAX_CHARS = 200_000
FETCH_TIMEOUT = 15.0
USER_AGENT = f"blank-search/{APP_VERSION} (local personal search)"
ALLOWED_CONTENT_TYPES = {"text/html", "application/xhtml+xml", "text/plain"}
REDIRECT_CODES = {301, 302, 303, 307, 308}

logger = logging.getLogger("blank.search")

app = FastAPI(title="blank. search", version=APP_VERSION)


# --------------------------------------------------------------------------- #
# Database (SQLite + FTS5)
# --------------------------------------------------------------------------- #

PAGES_SQL = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS pages USING fts5("
    "url UNINDEXED, title, content, "
    "tokenize='unicode61 remove_diacritics 2', prefix='2 3')"
)
PAGES_NEW_SQL = PAGES_SQL.replace("IF NOT EXISTS pages ", "IF NOT EXISTS pages_new ", 1)
META_SQL = "CREATE TABLE IF NOT EXISTS pages_meta (url TEXT PRIMARY KEY, indexed_at TEXT NOT NULL)"

_schema_lock = threading.Lock()


def _db_path() -> Path:
    return Path(os.getenv("BLANK_DB_PATH", str(ROOT / "index.db")))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ensure_schema(con: sqlite3.Connection) -> None:
    """Create or migrate tables. Old databases are rebuilt with the better tokenizer."""
    with _schema_lock:
        row = con.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='pages'"
        ).fetchone()
        if row is None:
            con.execute(PAGES_SQL)
        elif "remove_diacritics" not in (row[0] or ""):
            # Rebuild the legacy FTS table (no prefix index, no diacritic folding).
            con.execute("BEGIN IMMEDIATE")
            try:
                con.execute("DROP TABLE IF EXISTS pages_new")
                con.execute(PAGES_NEW_SQL)
                con.execute(
                    "INSERT INTO pages_new(url, title, content) "
                    "SELECT url, title, content FROM pages"
                )
                con.execute("DROP TABLE pages")
                con.execute("ALTER TABLE pages_new RENAME TO pages")
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
        con.execute(META_SQL)
        con.execute(
            "INSERT OR IGNORE INTO pages_meta(url, indexed_at) SELECT url, ? FROM pages",
            (_now(),),
        )


@contextmanager
def db():
    con = sqlite3.connect(_db_path(), timeout=10)
    con.row_factory = sqlite3.Row
    try:
        _ensure_schema(con)
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def _save_page(url: str, title: str, content: str) -> str:
    now = _now()
    with db() as con:
        con.execute("DELETE FROM pages WHERE url=?", (url,))
        con.execute("INSERT INTO pages(url, title, content) VALUES (?, ?, ?)", (url, title, content))
        con.execute(
            "INSERT INTO pages_meta(url, indexed_at) VALUES (?, ?) "
            "ON CONFLICT(url) DO UPDATE SET indexed_at=excluded.indexed_at",
            (url, now),
        )
    return now


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _clean_text(value) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())


def _url_key(url: str) -> str:
    """Normalised key used only to de-duplicate results."""
    try:
        p = urlsplit(url)
        host = (p.hostname or "").lower()
        if p.port and p.port not in (80, 443):
            host = f"{host}:{p.port}"
        return urlunsplit((p.scheme.lower(), host, p.path.rstrip("/") or "/", p.query, ""))
    except ValueError:
        return url


def _query_terms(q: str) -> list[str]:
    terms: list[str] = []
    for term in re.findall(r"\w+", q.lower()):
        if term not in terms:
            terms.append(term)
        if len(terms) >= MAX_QUERY_TERMS:
            break
    return terms


def _match_expr(terms: list[str], operator: str) -> str:
    return f" {operator} ".join(f'"{term}"*' for term in terms)


def _local_search(con: sqlite3.Connection, terms: list[str], limit: int = LOCAL_RESULT_LIMIT) -> list[dict]:
    if not terms:
        return []
    sql = (
        "SELECT url, title, snippet(pages, 2, '', '', '…', 28) AS snip "
        "FROM pages WHERE pages MATCH ? "
        "ORDER BY bm25(pages, 0.0, 8.0, 1.0) LIMIT ?"
    )
    # Prefer pages matching every term; fill up with partial matches.
    rows = list(con.execute(sql, (_match_expr(terms, "AND"), limit)))
    if len(rows) < limit and len(terms) > 1:
        seen = {r["url"] for r in rows}
        for row in con.execute(sql, (_match_expr(terms, "OR"), limit * 2)):
            if len(rows) >= limit:
                break
            if row["url"] not in seen:
                seen.add(row["url"])
                rows.append(row)
    return [
        {"url": r["url"], "title": r["title"], "content": r["snip"] or "", "source": "local"}
        for r in rows
    ]


def _searxng_url() -> str:
    return os.getenv("SEARXNG_URL", "http://127.0.0.1:8080").rstrip("/")


def _searxng_timeout() -> float:
    try:
        return max(1.0, float(os.getenv("SEARXNG_TIMEOUT", "15")))
    except ValueError:
        return 15.0


class SearxngError(RuntimeError):
    pass


@dataclass
class WebPage:
    results: list[dict]
    had_web_candidates: bool = False


AD_DOMAINS = frozenset({
    "doubleclick.net", "googleadservices.com", "googlesyndication.com",
    "adservice.google.com", "adservice.google.cl", "adsrvr.org",
    "amazon-adsystem.com", "adnxs.com", "criteo.com", "taboola.com", "outbrain.com",
})
AD_GOOGLE_HOSTS = frozenset({"google.com", "google.cl", "www.google.com", "www.google.cl"})
TRACKING_PARAMS = frozenset({"gclid", "dclid", "fbclid", "msclkid", "gbraid", "wbraid", "twclid", "ttclid", "mc_cid", "mc_eid"})


def _web_url(value: object) -> SplitResult | None:
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
        if url.scheme in {"http", "https"} and url.hostname and url.username is None:
            return url
    except ValueError:
        pass
    return None


def _advertising_url(url: SplitResult) -> bool:
    host = (url.hostname or "").rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in AD_DOMAINS) or (
        host in AD_GOOGLE_HOSTS
        and any(url.path == path or url.path.startswith(path + "/") for path in ("/aclk", "/pagead"))
    )


def _result_url(value: str, url: SplitResult) -> str:
    parts = url.query.split("&")
    keys = [unquote_plus(part.split("=", 1)[0]).lower() for part in parts]
    # CDN and download signatures can depend on the exact query string.
    if any(key in {"signature", "sig", "token", "auth", "hmac", "hash", "policy", "key-pair-id"}
           or key.startswith(("x-amz-", "x-goog-")) for key in keys):
        return value
    clean = [part for part, key in zip(parts, keys) if key not in TRACKING_PARAMS and not key.startswith("utm_")]
    return value if clean == parts else url._replace(query="&".join(clean)).geturl()


async def fetch_web(q: str, category: str, pageno: int = 1) -> WebPage:
    """Query SearXNG and normalise its JSON results."""
    params = {"q": q, "format": "json", "categories": category, "pageno": pageno}
    try:
        async with httpx.AsyncClient(
            timeout=_searxng_timeout(), headers={"Accept": "application/json", "User-Agent": USER_AGENT}
        ) as client:
            response = await client.get(f"{_searxng_url()}/search", params=params)
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("SearXNG request failed: %s", exc)
        raise SearxngError(str(exc)) from exc

    raw = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return WebPage([])

    results: list[dict] = []
    had_web_candidates = False
    for item in raw:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        parsed = _web_url(url)
        if parsed is None:
            continue
        had_web_candidates = True
        if _advertising_url(parsed) or any(item.get(field) is True for field in ("is_ad", "sponsored", "is_sponsored")):
            continue
        url = _result_url(url, parsed)
        clean = {
            "url": url,
            "title": _clean_text(item.get("title")) or url,
            "content": _clean_text(item.get("content")),
            "source": "web",
        }
        if category == "images":
            thumb = item.get("thumbnail_src") or item.get("thumbnail") or item.get("img_src")
            thumb_url = _web_url(thumb)
            if thumb_url is not None and not _advertising_url(thumb_url):
                clean["thumbnail"] = _result_url(thumb, thumb_url)
        published = item.get("publishedDate")
        if isinstance(published, str) and published.strip():
            clean["published_at"] = published.strip()
        results.append(clean)
    return WebPage(results, had_web_candidates)


async def _searxng_available() -> bool:
    try:
        async with httpx.AsyncClient(timeout=1.5) as client:
            response = await client.get(f"{_searxng_url()}/healthz")
            return response.status_code == 200
    except httpx.HTTPError:
        return False


# --------------------------------------------------------------------------- #
# Page fetching / readability extraction
# --------------------------------------------------------------------------- #


class _TextExtractor(HTMLParser):
    SKIP = {
        "script", "style", "noscript", "template", "svg", "canvas", "iframe",
        "nav", "footer", "aside", "form", "button", "select", "textarea",
    }
    BLOCK = {
        "p", "div", "br", "hr", "li", "ul", "ol", "section", "article", "header",
        "main", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "td", "th", "table",
        "blockquote", "pre", "figure", "figcaption", "dd", "dt", "body",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self._in_h1 = False
        self._title_parts: list[str] = []
        self._h1_parts: list[str] = []
        self._parts: list[str] = []
        self._meta_desc = ""

    def handle_starttag(self, tag, attrs):
        if tag == "meta" and self._skip_depth == 0:
            values = {k.lower(): (v or "") for k, v in attrs}
            key = (values.get("name") or values.get("property") or "").lower()
            if key in {"description", "og:description"} and not self._meta_desc:
                self._meta_desc = values.get("content", "").strip()
            return
        if tag in self.SKIP:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag == "title":
            self._in_title = True
        elif tag == "h1":
            self._in_h1 = True
        if tag in self.BLOCK:
            self._parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag == "title":
            self._in_title = False
        elif tag == "h1":
            self._in_h1 = False
        if tag in self.BLOCK:
            self._parts.append("\n")

    def handle_data(self, data):
        if self._skip_depth:
            return
        if self._in_title:
            self._title_parts.append(data)
            return
        if self._in_h1:
            self._h1_parts.append(data)
        self._parts.append(data)

    def result(self) -> tuple[str, str]:
        lines = [" ".join(line.split()) for line in "".join(self._parts).splitlines()]
        lines = [line for line in lines if line]
        deduped: list[str] = []
        for line in lines:
            if not deduped or deduped[-1] != line:
                deduped.append(line)
        text = "\n".join(deduped)
        meta = _clean_text(self._meta_desc)
        title = _clean_text("".join(self._title_parts)) or _clean_text("".join(self._h1_parts))
        if meta and len(text) < 200:
            text = f"{meta}\n{text}".strip()
        return title or meta, text


def extract_readable(html_text: str) -> tuple[str, str]:
    parser = _TextExtractor()
    parser.feed(html_text)
    parser.close()
    return parser.result()


def _allow_private_fetch() -> bool:
    return os.getenv("BLANK_ALLOW_PRIVATE_FETCH", "").strip().lower() in {"1", "true", "yes", "on"}


async def _ensure_public_url(url: str) -> None:
    """Block SSRF to local/private networks when fetching a page to index."""
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        raise HTTPException(400, "Only http(s) URLs can be fetched")
    host = parts.hostname
    if not host:
        raise HTTPException(400, "URL has no host")
    if _allow_private_fetch():
        return
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise HTTPException(400, f"Could not resolve host: {host}") from exc
    for info in infos:
        address = str(info[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            continue
        if not ip.is_global:
            raise HTTPException(400, "Refusing to fetch private or local network addresses")


async def _download_text(url: str) -> tuple[str, str, str]:
    """Download a page with manual redirect handling and a size cap."""
    current = url
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
    }
    async with httpx.AsyncClient(timeout=FETCH_TIMEOUT, follow_redirects=False, headers=headers) as client:
        for _ in range(6):
            await _ensure_public_url(current)
            async with client.stream("GET", current) as response:
                if response.status_code in REDIRECT_CODES:
                    location = response.headers.get("location")
                    if not location:
                        raise HTTPException(502, f"Upstream returned HTTP {response.status_code} without a Location header")
                    current = urljoin(current, location)
                    continue
                if response.status_code >= 300:
                    raise HTTPException(502, f"Upstream returned HTTP {response.status_code}")
                content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if content_type and content_type not in ALLOWED_CONTENT_TYPES:
                    raise HTTPException(415, f"Unsupported content type: {content_type}")
                charset = response.charset_encoding or "utf-8"
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    if not chunk:
                        continue
                    remaining = MAX_FETCH_BYTES - total
                    if remaining <= 0:
                        break
                    piece = chunk[:remaining]
                    chunks.append(piece)
                    total += len(piece)
                    if total >= MAX_FETCH_BYTES:
                        break
                final_url = str(response.url)
                raw = b"".join(chunks)
                break
        else:
            raise HTTPException(400, "Too many redirects")
    try:
        text = raw.decode(charset, errors="replace")
    except LookupError:
        text = raw.decode("utf-8", errors="replace")
    return final_url, content_type or "text/html", text


# --------------------------------------------------------------------------- #
# Models
# --------------------------------------------------------------------------- #


class Page(BaseModel):
    url: HttpUrl
    title: str = Field(min_length=1, max_length=MAX_TITLE)
    content: str = Field(min_length=1, max_length=MAX_CONTENT)


class FetchRequest(BaseModel):
    url: HttpUrl


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    return response


app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.get("/")
def home():
    return FileResponse(ROOT / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/status")
async def status():
    with db() as con:
        indexed = con.execute("SELECT COUNT(*) FROM pages_meta").fetchone()[0]
    return {
        "app": "blank. search",
        "version": APP_VERSION,
        "indexed": indexed,
        "searxng": await _searxng_available(),
        "categories": list(CATEGORIES),
    }


@app.post("/index")
def index(page: Page):
    title = _clean_text(page.title)[:MAX_TITLE] or str(page.url)
    indexed_at = _save_page(str(page.url), title, page.content)
    return {"indexed": True, "url": str(page.url), "indexed_at": indexed_at}


@app.get("/documents")
def documents(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    with db() as con:
        total = con.execute("SELECT COUNT(*) FROM pages_meta").fetchone()[0]
        rows = con.execute(
            "SELECT m.url AS url, COALESCE(p.title, m.url) AS title, m.indexed_at AS indexed_at, "
            "COALESCE(p.content, '') AS content "
            "FROM pages_meta m LEFT JOIN pages p ON p.url = m.url "
            "ORDER BY m.indexed_at DESC, m.rowid DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
    items = [
        {
            "url": r["url"],
            "title": r["title"],
            "indexed_at": r["indexed_at"],
            "chars": len(r["content"]),
            "excerpt": " ".join(r["content"].split())[:180],
        }
        for r in rows
    ]
    return {"total": total, "items": items}


@app.delete("/index")
def unindex(url: str = Query(min_length=1, max_length=4096)):
    with db() as con:
        exists = con.execute("SELECT 1 FROM pages WHERE url=? LIMIT 1", (url,)).fetchone() is not None
        con.execute("DELETE FROM pages WHERE url=?", (url,))
        con.execute("DELETE FROM pages_meta WHERE url=?", (url,))
    return {"deleted": exists, "url": url}


@app.post("/fetch")
async def fetch_and_index(request: FetchRequest):
    url = str(request.url)
    try:
        final_url, content_type, raw_text = await _download_text(url)
    except HTTPException:
        raise
    except httpx.HTTPError as exc:
        logger.warning("Fetch failed for %s: %s", url, exc)
        raise HTTPException(502, f"Could not fetch URL ({exc.__class__.__name__})") from exc
    except ValueError as exc:
        raise HTTPException(400, "Invalid URL") from exc

    if content_type == "text/plain":
        title, body = "", raw_text.strip()
    else:
        title, body = extract_readable(raw_text)
    body = body.strip()[:FETCH_MAX_CHARS]
    if not body:
        raise HTTPException(422, "No readable text found on that page")
    host = urlsplit(final_url).hostname or final_url
    title = _clean_text(title)[:MAX_TITLE] or host
    indexed_at = _save_page(final_url, title, body)
    return {
        "indexed": True,
        "url": final_url,
        "title": title,
        "chars": len(body),
        "indexed_at": indexed_at,
    }


@app.get("/search")
async def search(
    q: str = Query(min_length=1, max_length=300),
    category: str = "general",
    page: int = Query(1, ge=1, le=10),
):
    if category not in CATEGORIES:
        raise HTTPException(400, "Invalid category")
    q = q.strip()
    if not q:
        raise HTTPException(400, "Empty query")

    results: list[dict] = []
    web_page = WebPage([])
    warning: str | None = None
    terms = _query_terms(q)

    if terms and page == 1 and category in {"local", "general"}:
        with db() as con:
            results = _local_search(con, terms)

    if category != "local":
        try:
            web_page = await fetch_web(q, category, page)
        except SearxngError:
            warning = "Web search unavailable. Check SearXNG."
        seen = {_url_key(item["url"]) for item in results}
        for item in web_page.results:
            key = _url_key(item["url"])
            if key in seen:
                continue
            seen.add(key)
            results.append(item)

    return {
        "results": results,
        "warning": warning,
        "page": page,
        "has_more": category != "local" and page < 10 and web_page.had_web_candidates,
    }
