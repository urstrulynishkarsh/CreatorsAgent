# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project status

CreatorOS is intended to become a multimodal, multi-agent AI platform for YouTube and Instagram creators. Right now it is only a foundation: a FastAPI app with health, system, authentication, creator (profile and memory), and language model endpoints, a database schema of which only the user, session, profile, and memory tables are used, and a React landing page with placeholder sections. There are no agents, and the frontend does not call the backend, so it has no login. LangGraph is planned for orchestration but is not a dependency.

## Commands

Backend, from `backend/` (Python 3.11+; the Docker image uses 3.12):

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
python -m pytest                                                        # all tests, no services needed
python -m pytest tests/test_health.py::test_not_ready_when_a_service_is_down  # one test
RUN_POSTGRES_TESTS=1 python -m pytest                                   # adds the tests marked needs_postgres, in a temporary database
RUN_LLM_TESTS=1 python -m pytest tests/test_llm_live.py                 # calls the provider in .env; may cost money
python -m app.db.init                                                   # apply migrations
alembic revision --autogenerate -m "describe the change"                # after changing a model
alembic check                                                           # fails if a model change has no migration
```

In Claude Code, activating the venv does not carry over to the next shell command, and a bare `pip` or `uvicorn` can silently use another Python install. Call the venv directly instead: `.venv/bin/python -m pytest`, `.venv/bin/python -m pip ...`, `.venv/bin/python -m uvicorn ...`.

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
- The local backend and the tests run without a `.env`, because every field in `Settings` has a default. Only Compose requires one.
- In Docker the backend never sees `.env`. It gets only the variables listed under `services.backend.environment` in `infrastructure/docker-compose.yml`. A new setting therefore needs adding to `Settings`, `.env.example`, and that block.
- Passwords in `Settings` are `SecretStr`; call `.get_secret_value()` only where a client is created.
- PostgreSQL and Redis are published on host ports 5433 and 6380 to avoid clashes with other projects. Inside the Compose network they are `postgres:5432` and `redis:6379`.
- `CORS_ORIGINS` is a JSON list. Vite uses `strictPort` on 5173 because the CORS defaults expect that exact port.
- `POSTGRES_PASSWORD` only takes effect when the data volume is first created; changing it later does not update an existing volume.

## Backend structure

- Each module in `app/api/` defines a `router`, which `app/main.py` includes. Feature routers go under `/api/v1`; `/health` and `/ready` stay at the root. Routes stay thin: logic goes in `app/services/`, and request and response models in `app/schemas/`.
- Handlers get what they need through `SettingsDep` and `InfrastructureDep` from `app/dependencies.py`.
- `Infrastructure` (`app/services/infrastructure.py`) owns the one SQLAlchemy async engine and the one Redis client. `lifespan` creates it and stores it on `app.state`; reuse its `engine` and `redis` rather than opening others.
- `get_settings()` is cached, and `main.py` also calls it at import time for logging, CORS, and app metadata. Overriding the dependency in a test does not change those.
- `/health` is liveness and must not depend on other services; Compose's health check uses it. `/ready` returns 503 unless PostgreSQL and Redis are reachable. It runs `SELECT 1` and a Redis `PING`, so wrong credentials also count as down. `/api/v1/system/status` reports the same checks but always returns 200.
- Every error has the body `{"error": {"code", "message", "details"}}` (`app/errors.py`). Raise `HTTPException` as usual. Unexpected exceptions are caught by `UnhandledErrorMiddleware`, which must be added before `CORSMiddleware`; otherwise browsers cannot read the 500 response.
- FastAPI documents its own 422 format by default, which is not the one returned. Routes that take input should declare `responses={422: {"model": ErrorResponse}}`.
- Logs are one JSON object per line. Pass context with `extra={...}` instead of formatting it into the message.
- API tests use the `set_infrastructure` fixture in `tests/conftest.py`. `TestClient(app)` without `with` skips `lifespan`, so a route that needs `Infrastructure` fails unless that fixture is used.

## Database

- Models are in `app/models/`, grouped by area, and must be exported from `app/models/__init__.py` or Alembic does not see them. Each has a `...Read` schema in `app/schemas/` that lists its fields explicitly.
- The app never creates tables or runs migrations at startup. `python -m app.db.init` applies them, and `migrations/env.py` takes the connection from `Settings`.
- Handlers use `SessionDep`. Nothing is saved without `await session.commit()`; uncommitted work is rolled back. An unreachable database becomes a 503 through `app/errors.py`.
- Relationships are not loaded automatically, and reading an unloaded one raises `MissingGreenlet`. Use `selectinload()` in the query.
- Enum columns are text with a CHECK constraint. Alembic does not detect changed values, so write that migration by hand.
- OAuth tokens use the `EncryptedSecret` column type, which takes and returns `SecretStr` and needs `TOKEN_ENCRYPTION_KEY`. Never add them to a schema.
- `EMBEDDING_DIMENSIONS` in `app/models/agents.py` is a placeholder until an embedding model is chosen. Changing it needs a migration. Clear `embedding` and `embedding_model` whenever a memory's `content` changes.
- `ContentItem.published_at` and `ContentMetric.captured_at` are the platform's times, not import times; experiments depend on them.
- Creator memories are deleted for real, so never copy their text into `audit_logs.details`.
- When adding an enum column to an existing table, Alembic leaves out its CHECK constraint. Add `op.create_check_constraint` by hand.
- Migrations must not import from `app`, and must not drop the `vector` extension.

## Authentication

- Protect a route with `CurrentUserDep`, or `Depends(require_role(...))` for a role. `get_current_user` alone returns None for guests, so it does not protect anything.
- Being logged in does not mean owning a record. Every query for a creator's data must also filter by the current user.
- Access tokens are short-lived JWTs that name an `auth_sessions` row, which is checked on every request. That is what makes logout and disabling a user immediate, so do not skip it. Roles are read from the database, not the token.
- Refresh tokens are random, single-use, stored as SHA-256, and sent only in an HttpOnly cookie. Replaying a used one revokes the session. The row lock in `_find_refresh_token` prevents using one twice at the same time.
- Login must answer identically for an unknown email, wrong password, and disabled account, including in timing: `verify_password` runs even without a user. Registration does reveal that an email is taken, because there is no email verification yet.
- Rate limits are counted in Redis (`app/services/rate_limit.py`). If Redis is down, login and registration return 503 rather than going unlimited.
- Without `JWT_SECRET_KEY`, the auth endpoints return 503; staging and production refuse to start.
- Pass passwords as `SecretStr`, and never log emails, passwords, or tokens. Use the user or session id.

## Creator profile and memories

- Routes in `app/api/creator.py` take `CurrentProfileDep`, which finds the profile through the current user or returns 404. The functions in `app/services/memories.py` take that profile's id and filter every query by it. Never take a user or profile id from a request.
- Another creator's memory must get the same 404 as a missing one.
- `DELETE` on a memory removes the row, as the retention rule requires. Archiving is `status`, is reversible, and hides the memory from `list_memories` by default and from `search_similar` always.
- Deleting a profile cascades to everything the creator has. Only the user account and `audit_logs` stay.
- `PUT /profile` replaces the whole profile, so a new profile field that a client does not send is cleared.
- `source` is set by the server, so that a client cannot pass off a memory as an agent's.
- An embedding model implements `Embedder` (`app/services/embeddings.py`), which `search_similar` takes as an argument. No implementation exists, so embeddings stay null; do not store made-up ones.
- PostgreSQL refuses NUL characters in text, and NaN in JSONB, which would become a 500. Request models must reject them; reuse the types in `app/schemas/creator_input.py`.

## Language models

- Use `LLMService` (`LLMDep` in routes), never a provider or an SDK directly. It adds the model allowlist, output limit, retries, time limit, and usage tracking.
- Providers in `app/llm/providers/` only translate requests, answers, and errors. `LLMProvider` in `base.py` adds timing and turns every failure into an `LLMError`. To add one: subclass it, then extend `Settings.llm_provider` and `factory.py`.
- `app/errors.py` maps each `LLMError` to a status. Its message goes to clients, so never put the provider's text in it: that can repeat the prompt.
- Never log prompts or answers, nor exceptions that quote them (the SDKs' errors, `ValidationError` of jsonschema). `configure_logging` silences the SDKs, which log whole requests at DEBUG.
- `usage` is None when a provider does not report it. Never estimate or replace it with zero.
- Only `LLMError` classes with `retryable = True` are retried, and `llm_timeout_seconds` covers all attempts. Timeouts are not retried. A stream is retried only before its first piece.
- Routes that call a model use `UserIdDep` from `app/api/llm.py`, which returns the database connection to the pool first. Holding it during a slow model call would exhaust the pool.
- JSON Schemas from clients must pass `check_schema` (`app/schemas/llm.py`). Validate with an explicit empty `Registry()`: by default jsonschema downloads remote `$ref`s.
- A plain model call has no table, only a log line. When an agent makes the call, copy usage, cost, and model from `LLMResponse` to its `AgentRun`.
- Tests replace only the network (`tests/llm.py`), so that the real SDKs are exercised.

## Frontend structure

`src/sections.ts` drives the navigation. `App.tsx` treats the first entry as the dashboard and renders all others as "not built yet" placeholders. There is no router; the active section is React state.

In Docker, nginx serves the build with its default config, which has no fallback to `index.html`. Adding a client-side router also means adding that fallback, or direct links and refreshes will return 404.

## Research constraints

`research/` holds the research questions and methodology that the system is meant to test. These parts affect how features should be built:

- Build a baseline first (one model, one prompt, no memory). Later components are added one at a time and must beat it, so each needs to be removable for comparison.
- Hold model, tools, inputs, and token budget constant between compared versions, and record model version, prompt, date, cost, and latency for runs.
- Nothing is published without the creator's approval, and creators can view, correct, and delete what the system remembers about them.
- Use creators' own data only with explicit consent, and public data only through official platform APIs.
- For performance prediction, train on earlier posts and test on later ones, so stored posts and metrics need reliable timestamps.
- Track clickbait and repetitiveness alongside engagement, and don't copy other creators' work in competitor research.
- No experiments have been run, so don't describe results as if they exist.
