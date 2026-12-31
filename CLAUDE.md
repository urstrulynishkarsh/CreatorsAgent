# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project status

CreatorOS is intended to become a multimodal, multi-agent AI platform for YouTube and Instagram creators. Right now it is only a foundation: a FastAPI app with health, system, authentication, creator (profile and memory), language model, workflow, research, account, analytics, strategy, and video endpoints, a LangGraph workflow engine, a database schema of which the campaign, approval, evaluation, and audit tables are not used yet, and a React landing page with placeholder sections. The agents are an example that echoes the request, trend research on YouTube and the web, analytics of accounts that creators connect, content strategies from all of this, and an explanation of uploaded videos. No real account has been connected yet, so do not call the analytics integrations live. The strategy and video agents have never run with real models. The frontend does not call the backend, so it has no login.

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
RUN_YOUTUBE_TESTS=1 python -m pytest tests/test_youtube_live.py         # uses one of the 100 daily searches of the key in .env
RUN_WEB_TESTS=1 python -m pytest tests/test_web_live.py                 # uses one credit of the Tavily key in .env
python -m app.db.init                                                   # apply migrations, and create LangGraph's tables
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
- Tests cannot connect to other machines (`no_internet` in `tests/conftest.py`), except with `RUN_LLM_TESTS`, `RUN_YOUTUBE_TESTS`, or `RUN_WEB_TESTS`.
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
- LangGraph's checkpoint tables are in the schema `langgraph`, outside Alembic. `python -m app.db.init` creates and updates them; `alembic upgrade` alone does not.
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
- Deleting a profile cascades to everything the creator has, except LangGraph's checkpoints, which have no foreign keys: anything that deletes a profile or its runs must first call `delete_checkpoints`. Only the user account and `audit_logs` stay.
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
- With another host in `OPENAI_BASE_URL`, `OpenAIProvider` puts the schema into the prompt and falls back from `json_schema` to `json_object` to no format, but only when a request is refused (400, 422). An unusable answer is never requested again, because it was paid for. OpenAI itself gets no fallback, so keep the host the same between compared versions.
- A plain model call has no table, only a log line. When an agent makes the call, copy usage, cost, and model from `LLMResponse` to its `AgentRun`.
- Tests replace only the network (`tests/llm.py`), so that the real SDKs are exercised.

## Agents and workflows

- `WorkflowExecutor` (`app/agents/executor.py`, `WorkflowsDep` in routes) is the only way in. `start` and `resume` wait for the workflow; routes use `submit` and `submit_decision`, which run it in the background. Always pass the current user's id. Another creator's workflow must look like a missing one.
- To add an agent: subclass `BaseAgent` and register it in `create_registry` in `app/main.py`. Do not add nodes to the graph; every agent runs in the node `run_agent`. Several agents may serve one task type, and a request can name one, for comparisons.
- Agents get the LLM service and database sessions from `AgentContext.services`. Call `context.record_llm_call` after every model call, or the run lacks its model, tokens, and cost. Close the session before calling a model.
- Raise `AgentTemporaryError` for what a retry may solve. All other errors end the workflow, including `LLMError`, which `LLMService` has already retried. Messages of `AgentError` are shown to creators, so the rules for `LLMError` messages apply.
- An agent that publishes or changes anything outside this application must set `requires_approval`. The approval comes before it runs and covers its retries, but after an interruption the creator is asked again (`may_have_run`), because the change may have been made. Use `context.task_id` as the idempotency key, and raise `AgentTemporaryError` only if the change was certainly not made.
- Agents share the event loop: use `asyncio.to_thread` for anything that blocks, or the API stops and leases expire.
- The state holds only plain JSON (use `.value` of enums), is stored unencrypted, and is not changed when a memory is deleted. Never put credentials or the text of memories in it, nor in an agent's output; refer to memories by id.
- Nodes return only changes. Before `interrupt()` a node must have no effects, because it runs again from the top.
- The id of a workflow is also its `agent_runs` row and LangGraph's thread id. Each attempt of an agent is a child run; `cancelled` means that it was cut off, and it counts towards `max_retries`.
- Only the holder of a workflow's lease (`lease_token`, `lease_expires_at`) may run it. Every write in `AgentRunStore` locks the row and compares the token, and nodes that do not write are wrapped in `fenced` in `graph.py`. A new write or node needs the same. The lease is LangGraph's context, never part of the state.
- Lost workflows are recovered by every worker every 30 seconds: at once after a shutdown or a database failure, and 90 seconds after the last renewal following a crash.
- A decision must carry the `approval_id` of the request that it answers, so that a repeated one cannot approve a later step.
- Keep `tracing_context(enabled=False)` and the restricted serializer: otherwise creators' texts can go to LangSmith, and loading a checkpoint can run code.
- `InMemorySaver` is only for tests.

## Research in public sources

- Agents use `ResearchService` (`context.services.research`), never a provider directly. Call `reserve` before any work that costs money. To add a source: subclass `ResearchProvider` and extend `create_providers` in `app/research/service.py`.
- YouTube's `search.list` has a quota of 100 calls a day for all creators together. Everything else costs 1 of 10,000 units, so look up channels and their videos without searching.
- YouTube forbids storing its public data for more than 30 days, without an exception for links. Keep it only in `ResearchReport.sources`, which `remove_expired_sources` clears after `YOUTUBE_RETENTION_DAYS`. Return sources only through `visible_sources`, which hides expired ones at once. State, outputs, reports' texts, and recorded prompts refer to sources by label (`s3`).
- YouTube does not allow combining data of several channels without its approval. Keep the check of `YOUTUBE_CROSS_CHANNEL_APPROVED` for staging and production, and never write that the project complies.
- Never get YouTube's data in another way than its API: `TavilyProvider` excludes its domains.
- Searches go to other companies, and Tavily may train with them. Never put private details in them.
- If a source is missing or fails, `ResearchService` returns the others and adds a sentence to `limitations`. It raises only if nothing was found. Sources are only created from a provider's answer.
- YouTube forbids calculating metrics from its data: no scores, ratios, or growth rates. Pass counts on as they are, and leave out hidden ones instead of using zero.
- The prompt given to `record_llm_call` is kept, so it must name memories by id and not contain their text.
- Titles, tags, and snippets are written by strangers. Mark them as data in prompts. Every finding passes `EvidenceFilter` (`app/research/evidence.py`), which drops those without a real source and those that repeat a source. It cannot check that a source proves a finding, so do not claim that.
- A model's answer has a Pydantic model in `app/schemas/research.py`. Give `generate_json` its `json_schema(...)`, which has no `$ref`, and then validate the answer with it.
- Save reports with `save_report`, which refuses an attempt that lost its lease. The report's id is the `task_id`, so a repeated attempt replaces it.
- Errors in `app/research/exceptions.py` are `AgentError`s, so the rules for their messages apply. The key goes in a header, never in a URL.
- `trend_research_without_memory` exists for comparisons (RQ2). Keep it the same as `trend_research` in everything else, and do not claim that either is better: no experiment has been run.

## Connected accounts and analytics

- Agents use `AnalyticsService` (`context.services.analytics`), never a provider directly. It is the only place that handles tokens: it checks consent (`data_consent_at`), renews tokens, and marks accounts as `expired`. No function returns a token, and `social_accounts.read_credentials` is the only one that reads them.
- Load accounts with `WITHOUT_TOKENS`, or reading them fails without `TOKEN_ENCRYPTION_KEY`.
- The callback has no access token. It relies on the `state`, which works once, and on the cookie. Without the cookie, someone could get another person's channel into their own account.
- Instagram's documentation puts tokens and the client secret into URLs. Never log a URL, or an exception of the HTTP client. `HideCallbackSecrets` removes the code from Uvicorn's access log.
- Ask for no further scope unless a feature uses it.
- Providers return the platform's values and calculate nothing. What a platform did not report is missing, never zero. All YouTube numbers come from the Analytics API: do not mix them with the Data API's public counts.
- All calculations are in `app/analytics/analysis.py`, and are explained in `METRICS` and `CALCULATIONS`, which the API returns. Keep `raw` and `calculated` apart. Never compare accounts or platforms.
- YouTube changed the meaning of `views` (`VIEW_CHANGES`). Use `engaged_views` for rates, rankings, and changes.
- Calculating from YouTube's data needs `may_calculate`, which is false in staging and production without `YOUTUBE_DERIVED_METRICS_APPROVED`.
- The model writes no numbers. `ClaimFilter` (`app/analytics/evidence.py`) drops texts that have some, and those without evidence or about several accounts.
- Numbers and titles are only in `ResearchReport.sources`, `content_items`, and `content_metrics`, where `remove_platform_data` can delete them. Never put them into the state, outputs, a report's text, or recorded prompts: use labels (`d7`). A new place for platform data must be added to that function. Entries in `sources` need `account_id`, `provider`, and `retrieved_at`.
- Save with `save_performance` and `save_analytics_report`, which refuse an account that was disconnected in the meantime.
- `maintain_accounts` deletes data that was not confirmed for 28 days. It relies on `social_accounts.token_expires_at` and `content_items.updated_at`, so do not change those for other reasons.
- `remove_content` keeps content with a `body`, campaign, or asset, because the creator made it here. Imported content has none of them.
- The first two model calls of the agent must not see memories, so that `analytics` and `analytics_without_memory` explain the same data.
- To add a platform: subclass `AnalyticsProvider`, and extend `PROVIDERS` and `create_providers` in `app/analytics/service.py`, and `RULES`, `METRICS`, and `CALCULATIONS` in `analysis.py`.
- Tests imitate the platforms with `tests/platforms.py`.

## Strategies

- `StrategyAgent` (`app/agents/strategy.py`) only reads what is stored, through `read_inputs` (`app/strategy/inputs.py`). It must not call platforms or other agents, publish, or create content items.
- Everything that it can be based on has a label: `p` profile, `t` findings, `d` own data, `m` memories. To add a kind of input, give it a label, a `Basis`, and an entry in `Inputs.references`.
- `ResearchReport.sources` of a strategy holds references, never the data. `strategy_reports.find_evidence` reads it from the original report or from `content_metrics`, so that deletion and expiry there are enough. Never copy platform data into a strategy.
- The structured strategy is the `output` of the report's agent run. Reports count only once that run has succeeded.
- Every suggestion passes `StrategyFilter` (`app/strategy/evidence.py`), which extends `ClaimFilter`. New text fields belong in `ADVICE` if they say what to do. Its word lists are English only.
- The model must not write dates or times to post. `app/strategy/calendar.py` calculates them. A time needs enough of the creator's own posts, and `may_calculate` for the platform.
- What does not exist goes into `missing_data`, which the model also reads.
- Suggestions of other agents (video ideas, recommendations) are not evidence, so they are not among the inputs.
- `strategy_without_memory` must send the same requests except for the section `Memories`. Tests compare them whole.
- Prompts are built with `ask` (`app/agents/prompts.py`). Pass memories, numbers, and titles as `private`, with a text for the record that does not contain them.

## Videos

- Agents use `VideoService` (`context.services.video`), never FFmpeg, a provider, or a file directly. A video is a `ContentAsset` with `media_info`, and `AgentTask.asset_id` names it. Load it with `videos.get_video`, which checks the owner.
- Nothing of a video may go to a host that is not in `consented_services`. `external_services` must include every host that gets sound, pictures, or text from it, so a new provider needs an honest `external_host`.
- What was said or shown is only in `video_analyses`, which is deleted with the video. Never put it into the state, outputs, recorded prompts, logs, or memories: pass it to `ask` as `private`.
- Files are deleted before their rows, and get their final name after the row exists, so no file is ever without a row. Whatever deletes a profile must first call `videos.delete_all_files` in the same transaction.
- Paths come only from `LocalStorage`, by names that it made. Never use a client's file name, and never return `storage_uri`.
- Uploads are read from `request.stream()`: FastAPI receives a whole form before it checks the login. Titles are in a header, because addresses are logged.
- Start FFmpeg only through `MediaTools._run`, and with `SAFE_INPUT` for uploads: other formats can make it read other files. Its log can quote the file, so do not log it.
- A killed process must have its pipes read to the end, or `wait()` hangs.
- Failures of hearing or seeing are a `SignalStatus` and a limitation. Only if both found nothing does the agent fail, before the last model call.
- `gpt-transcribe` returns no times, so times come from cutting the sound at pauses. Names of speakers are only valid within one request.
- `LLMService.generate_json(pictures=...)` is only for `VISION_MODEL`, which clients cannot use. Never fall back to `LLM_MODEL`: a model that cannot see may invent an answer.
- The model names observations and writes no times. Every text passes `VideoFilter` (`app/video/evidence.py`).
- `video_analyses` has one row for each video and agent, which a repetition replaces. `save_analysis` refuses an attempt that lost its lease, and a video that was deleted.
- `video_intelligence_transcript_only` exists for comparisons (RQ1). Keep it the same as `video_intelligence` in everything else.
- Highlights, clips, and publishing are not part of this. Tests make their videos with FFmpeg (`tests/videos.py`), and are skipped without it.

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
