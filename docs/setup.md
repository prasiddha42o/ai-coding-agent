# Setup

The database is [Neon](https://neon.tech) (serverless Postgres) — there's
no local Postgres to install or run, in Docker or otherwise. Everything
else offers two ways to run: Docker Compose (fastest, matches production),
or running the backend/frontend directly (better for active development —
hot reload, breakpoints, etc).

## Database: Neon

1. Create a project at [neon.tech](https://neon.tech) (or use an existing
   one) and grab its connection string from the Neon console — Dashboard
   → your project → **Connection Details**.
2. Use the **direct** connection string, not the `-pooler` one. This app
   is a persistent server process with its own SQLAlchemy connection
   pool, so it doesn't need Neon's built-in PgBouncer the way a
   serverless/edge function would — and skipping it avoids PgBouncer
   transaction-mode caveats (e.g. server-side prepared statements)
   entirely.
3. Put it in `backend/.env` as `DATABASE_URL` (see `.env.example` for the
   shape). Neon requires TLS — the connection string needs
   `?sslmode=require`.

`backend/database/session.py` is tuned for a remote/serverless Postgres:
`pool_recycle=300` retires pooled connections every 5 minutes, before
Neon's idle timeout drops them. It deliberately skips `pool_pre_ping`,
whose extra round trip on every request is slow against a distant
region. For the snappiest UI, create the Neon project in the region
nearest you.

CI is the one place that still uses a disposable local Postgres — see
`.github/workflows/ci.yml`. That's a deliberate, separate choice: a
throwaway `postgres:16-alpine` service container is faster, free, and
keeps test runs from touching a real Neon branch, regardless of what the
app itself connects to elsewhere.

## Option A — Docker Compose

Requires Docker and a `backend/.env` with `DATABASE_URL` set (see above —
`backend-migrate` and `backend` both load that file via `env_file`).

```bash
cd docker
docker compose up -d
```

This builds and starts three things: a one-shot `backend-migrate`
container that applies Alembic migrations against Neon and exits, the
FastAPI backend, and the Next.js frontend.

- Frontend: http://localhost:3000
- Backend: http://localhost:8000 (docs at `/docs`)

The backend uses Claude when `LLM_PROVIDER=anthropic` (the default) and
`ANTHROPIC_API_KEY` is set in `backend/.env`. Without a key — or with
`LLM_PROVIDER=mock` — it falls back to an offline mock: everything up to
plan approval works, but the mock proposes no file changes, so code
generation stops there. Apply, test and commit need a real model — Claude,
or a free local one (next section).

Stop everything with `docker compose stop`.

## Free local model: Ollama

No API key or cost: [Ollama](https://ollama.com) serves an open model on
your own machine, and your code never leaves it.

```bash
brew install ollama            # or the installer from ollama.com
ollama serve                   # leave running (the macOS app does this for you)
ollama pull qwen2.5-coder:7b   # ~5 GB; a coding model that fits in 16 GB RAM
```

Then in `backend/.env`:

```bash
LLM_PROVIDER=ollama
OLLAMA_MODEL=qwen2.5-coder:7b
# Only when the backend runs in Docker (Option A):
# OLLAMA_BASE_URL=http://host.docker.internal:11434
```

Trade-offs: a 7B local model plans and edits noticeably worse than Claude,
especially across several files, and is slow on a laptop (minutes for a
full-file rewrite; `OLLAMA_TIMEOUT_SECONDS` defaults to 600). The diff
review before apply is what makes that safe — read the diffs. With 32 GB+
RAM, `qwen2.5-coder:14b` or larger is a clear step up. Ollama silently
drops whatever doesn't fit its context window, so if plans seem to ignore
parts of your repository, raise `OLLAMA_NUM_CTX` (default 16384) as far as
your RAM allows.

## Option B — Run directly

### Backend

Requires Python 3.11+, a Neon connection string (see above), and
`ripgrep` (`brew install ripgrep` / `apt install ripgrep`) on PATH for
code search.

```bash
cd backend
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

cp .env.example .env    # then edit DATABASE_URL, JWT_SECRET_KEY, etc.

# Alembic's script_location is relative to backend/, so run it from there:
python -m alembic upgrade head

# from the repo root, so `backend.*` imports resolve:
cd ..
uvicorn backend.main:app --reload --port 8000
```

Run the test suite (uses whatever `DATABASE_URL` is set in your
environment — including Neon; each test runs inside a rolled-back
SAVEPOINT, so it's safe to point at a real database):

```bash
pytest backend/tests -v
```

### Frontend

Requires Node 22+.

```bash
cd frontend
npm install
cp .env.local.example .env.local   # NEXT_PUBLIC_API_BASE_URL
npm run dev
```

Visit http://localhost:3000.

## Common gotchas

- **Which `.env` is used?** Always `backend/.env`, whatever directory you
  start uvicorn, pytest or Alembic from — `core/config.py` locates it
  relative to itself. Real environment variables override it.
- **The Testing Agent runs the imported repository's tests on the backend
  host, unsandboxed.** Only import repositories you trust when running
  directly (Option B); Docker Compose (Option A) keeps it in a container.

- **`ModuleNotFoundError: No module named 'backend'`** running Alembic or
  pytest directly: you're running from the wrong directory, or without the
  repo root on `PYTHONPATH`. `pytest.ini` at the repo root sets this up
  automatically for pytest; for Alembic, `cd backend` first (see above).
- **bcrypt/passlib error on registration** (`password cannot be longer than
  72 bytes...` at import time): passlib 1.7.4 (unmaintained) is
  incompatible with `bcrypt>=4.1`'s self-test. `requirements.txt` pins
  `bcrypt==4.0.1` for this reason — if you've installed dependencies some
  other way, make sure that pin held.
- **`tree-sitter-languages` import errors**: it's incompatible with
  `tree-sitter>=0.22`; `requirements.txt` pins `tree-sitter==0.21.3`.
- **`sslmode` errors / connection refused to Neon**: make sure
  `?sslmode=require` is on the connection string, and that you copied the
  direct (not pooled) host from the Neon console.
