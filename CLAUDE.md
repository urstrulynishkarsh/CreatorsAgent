# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project status

CreatorOS is intended to become a multimodal, multi-agent AI platform for YouTube and Instagram creators. Right now it is only a foundation: a FastAPI app with health endpoints, and a React landing page with placeholder sections. There are no agents, database schema, or database/Redis clients yet, and the frontend does not call the backend. LangGraph is planned for orchestration but is not a dependency.

## Commands

Backend, from `backend/` (Python 3.11+; the Docker image uses 3.12):

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
python -m pytest                                                        # all tests, no services needed
python -m pytest tests/test_health.py::test_not_ready_when_a_service_is_down  # one test
```

Frontend, from `frontend/` (Node 20.19+ or 22.12+, not 21):

```bash
npm ci
npm run dev
npm run build   # type-check (tsc --noEmit) and production build
```

No linter or formatter is configured, and the frontend has no tests; `npm run build` is its only check.

Docker, from the repository root. `.env` must exist (copy `.env.example`) with `POSTGRES_PASSWORD` and `REDIS_PASSWORD` set, or Compose refuses to start:

```bash
docker compose --env-file .env -f infrastructure/docker-compose.yml up --build            # everything
docker compose --env-file .env -f infrastructure/docker-compose.yml up -d postgres redis  # only the data services
```

The Docker backend and frontend use the same host ports (8000, 5173) as the local dev servers, so don't run both. The containers run built images without mounted source, so code changes need `--build`.

## Configuration

A single `.env` at the repository root serves both Compose and the backend, and the pieces have to be kept in step:

- `backend/app/config.py` reads the root `.env` directly when run locally. Real environment variables override it, and unknown keys are ignored.
- In Docker the backend never sees `.env`. It gets only the variables listed under `services.backend.environment` in `infrastructure/docker-compose.yml`. A new setting therefore needs adding to `Settings`, `.env.example`, and that block.
- `Settings` has no database name, user, or password fields, and Compose does not pass them to the backend. The first real PostgreSQL or Redis client will need both.
- PostgreSQL and Redis are published on host ports 5433 and 6380 to avoid clashes with other projects. Inside the Compose network they are `postgres:5432` and `redis:6379`.
- `CORS_ORIGINS` is a JSON list. Vite uses `strictPort` on 5173 because the CORS defaults expect that exact port.
- `POSTGRES_PASSWORD` only takes effect when the data volume is first created; changing it later does not update an existing volume.

## Backend structure

- Each module in `app/api/` defines a `router`, which `app/main.py` includes. Handlers get settings through `Depends(get_settings)`.
- `get_settings()` is cached, and `main.py` also calls it at import time for logging, CORS, and app metadata. Overriding the dependency in a test does not change those.
- `/health` is liveness and must not depend on other services; Compose's health check uses it. `/ready` returns 503 unless PostgreSQL and Redis are reachable. It is only a TCP check, meant to be replaced with real queries once a database layer exists.
- Tests replace `health.is_reachable` with a stub rather than connecting to anything.

## Frontend structure

`src/sections.ts` drives the navigation. `App.tsx` treats the first entry as the dashboard and renders all others as "not built yet" placeholders. There is no router; the active section is React state.

## Research constraints

`research/` holds the research questions and methodology that the system is meant to test. These parts affect how features should be built:

- Build a baseline first (one model, one prompt, no memory). Later components are added one at a time and must beat it, so each needs to be removable for comparison.
- Hold model, tools, inputs, and token budget constant between compared versions, and record model version, prompt, date, cost, and latency for runs.
- Nothing is published without the creator's approval, and creators can view, correct, and delete what the system remembers about them.
- Use creators' own data only with explicit consent, and public data only through official platform APIs.
- No experiments have been run, so don't describe results as if they exist.
