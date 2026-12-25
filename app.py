import os, sqlite3, re
from pathlib import Path
from urllib.parse import urlsplit
import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, HttpUrl

app = FastAPI(title="blank. search", version="0.1.0")
ROOT = Path(__file__).resolve().parent
def db():
    con = sqlite3.connect(ROOT / "index.db")
    con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS pages USING fts5(url UNINDEXED, title, content)")
    return con

class Page(BaseModel):
    url: HttpUrl
    title: str
    content: str

@app.get("/")
def home():
    return FileResponse(ROOT / "index.html")

@app.post("/index")
def index(page: Page):
    with db() as con:
        con.execute("DELETE FROM pages WHERE url=?", (str(page.url),))
        con.execute("INSERT INTO pages VALUES (?, ?, ?)", (str(page.url), page.title, page.content))
    return {"indexed": True}

@app.get("/search")
async def search(q: str = Query(min_length=1,max_length=300), category: str = "general"):
    if category not in {"general","images","news","it","local"}:
        raise HTTPException(400,"Invalid category")
    results, warning = [], None
    terms = re.findall(r"\w+", q)
    if terms and category in {"general","local"}:
        with db() as con:
            rows = con.execute("SELECT url,title,snippet(pages,2,'','','…',24) FROM pages WHERE pages MATCH ? ORDER BY rank LIMIT 20", (" OR ".join('"'+t+'"' for t in terms),)).fetchall()
        results = [{"url":u,"title":t,"content":c,"source":"local"} for u,t,c in rows]
    if category != "local":
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                r = await client.get(os.getenv("SEARXNG_URL","http://127.0.0.1:8080").rstrip("/")+"/search", params={"q":q,"format":"json","categories":category})
                r.raise_for_status()
                seen = {x["url"] for x in results}
                for x in r.json().get("results",[]):
                    u = x.get("url","")
                    if urlsplit(u).scheme in {"http","https"} and u not in seen:
                        results.append({"url":u,"title":x.get("title") or u,"content":x.get("content") or "","source":"web"})
                        seen.add(u)
        except (httpx.HTTPError, ValueError):
            warning = "Web search unavailable. Check SearXNG."
    return {"results":results,"warning":warning}
