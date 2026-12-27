# blank. search

Personal, local-first search. v0.2.4

## Features

- Web search through your own SearXNG instance — no paid API keys, no tracking.
- Local SQLite/FTS5 index merged into every search: diacritic-insensitive
  (`cancion` finds `canción`), prefix matching, title-weighted ranking.
- `POST /fetch` downloads any URL, extracts readable text and indexes it locally
  (manual redirect handling, response size cap, SSRF protection).
- Pagination (`Load more`), image previews, news dates and results de-duplicated across pages.
- Filters web results marked as sponsored and known advertising destinations. Removes common tracking parameters from result links and previews when the URL does not look signed.
- Clean interface: dark mode, keyboard shortcuts (`/` to search, `Esc` to clear),
  recent searches, `+ Index` button on results, paginated local index manager — all with
  zero external assets.
- Test suite (`pytest`) covering the API, migration of old databases and the
  readability extraction.

## Quick start (Docker)

```
docker compose up -d
python -m pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. SearXNG runs on port 8080.

On Android, Chrome can add Blank.search to the home screen from a trusted HTTPS or loopback address. The app still needs a reachable Blank.search server for search and indexing. For a local Android test with an authorized device, use `adb reverse tcp:8000 tcp:8000` and open `http://127.0.0.1:8000` on the phone.

## Windows without Docker (WSL)

SearXNG can run natively inside WSL Ubuntu instead of Docker:

- `/opt/searxng` — SearXNG source, `/opt/searxng-venv` — its virtualenv
- `/etc/searxng/settings.yml` — config (JSON format enabled, binds `0.0.0.0:8080`)
- `/usr/local/bin/blank-searxng-start.sh` — idempotent start helper

Then on Windows:

```
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\start.ps1        # starts SearXNG (WSL) + the app, opens the browser
.\stop.ps1         # stops both
```

## API

| Method | Path | Description |
| --- | --- | --- |
| GET | `/` | Web interface |
| GET | `/search?q=…&category=general\|images\|news\|it\|local&page=1..10` | Search; returns `{results, warning, page, has_more}` |
| POST | `/index` | Upsert `{url, title, content}` into the local index |
| POST | `/fetch` | `{url}` — fetch page, extract text, index it |
| GET | `/documents?limit=&offset=` | List indexed pages |
| DELETE | `/index?url=…` | Remove a page from the index |
| GET | `/status` | `{version, indexed, searxng, categories}` |

Interactive docs at `/docs`.

## Configuration (environment variables)

| Variable | Default | Description |
| --- | --- | --- |
| `BLANK_DB_PATH` | `./index.db` | SQLite database location |
| `SEARXNG_URL` | `http://127.0.0.1:8080` | SearXNG base URL |
| `SEARXNG_TIMEOUT` | `15` | Web search timeout (seconds) |
| `BLANK_ALLOW_PRIVATE_FETCH` | unset | Set to `1` to allow `/fetch` on private/loopback addresses |

## Privacy and security

Everything runs on `127.0.0.1` — do not expose the server publicly.
External engines receive your search queries and may rate-limit requests.
The local index never leaves your machine.
