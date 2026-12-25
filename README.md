# blank. search
Personal, local-first search. v0.1.0

Run `docker compose up -d`, then `python -m pip install -r requirements.txt` and `python -m uvicorn app:app --host 127.0.0.1 --port 8000`. Open http://127.0.0.1:8000. SearXNG runs on port 8080. No paid API keys. External engines receive search queries and may rate-limit requests. Local index: POST /index with JSON url, title, content. Do not expose the server publicly. 
