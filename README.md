# CreatorOS

An autonomous multimodal multi-agent AI platform for YouTube and Instagram creators, featuring creator memory, trend research, video intelligence, content generation, and feedback-driven optimization.

**Status:** project foundation. The API has health, system, authentication, creator, and language model endpoints, and the frontend is a landing page with placeholder sections. Through the API, users can register, log in, describe themselves in a creator profile, save memories, and generate text with a language model. The rest of the database schema is in place, but no endpoint uses it yet, and there are no agents.

## Stack

- **Backend:** Python 3.11+, FastAPI, SQLAlchemy, Alembic
- **Frontend:** React, TypeScript, Vite
- **Language models:** Google Gemini, OpenAI, or local models with Ollama
- **Infrastructure:** PostgreSQL with pgvector, Redis, Docker Compose
- **Planned:** LangGraph for agent orchestration

## Run everything with Docker

Start Docker Desktop, then run from the repository root:

```bash
cp .env.example .env
# Open .env and set POSTGRES_PASSWORD and REDIS_PASSWORD, then:
docker compose --env-file .env -f infrastructure/docker-compose.yml up --build
```

| Address | What it is |
| --- | --- |
| http://localhost:5173 | Frontend |
| http://localhost:8000/docs | Interactive API documentation |
| http://localhost:8000/health | Is the API running? |
| http://localhost:8000/ready | Can the API query PostgreSQL and Redis? Returns 503 if not |
| http://localhost:8000/api/v1/system/info | Application name, version, and environment |
| http://localhost:8000/api/v1/system/status | State of the backend, PostgreSQL, and Redis |

Press Ctrl+C to stop. To remove the containers but keep the data:

```bash
docker compose --env-file .env -f infrastructure/docker-compose.yml down
```

The database starts empty. Create the tables as described in [Database](#database).

PostgreSQL sets its password only when its data volume is first created. Changing `POSTGRES_PASSWORD` later does not change the password in an existing volume.

## Run the code directly

This reloads automatically when you edit code. `/ready` returns 503 unless PostgreSQL and Redis are running. To start only those two in Docker, run from the repository root:

```bash
docker compose --env-file .env -f infrastructure/docker-compose.yml up -d postgres redis
```

They are published on ports 5433 and 6380 to avoid clashing with other projects. Stop the Docker backend and frontend first, since they use the same ports as the commands below.

**Backend**, from `backend/`:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

**Frontend**, from `frontend/`. Requires Node 20.19+ or 22.12+ (not 21):

```bash
npm ci
npm run dev
```

## Database

The API never creates or changes tables. Do it yourself after installing, and after pulling new migrations. It is safe to repeat, and only applies what is missing:

```bash
# From backend/, with the virtual environment active
python -m app.db.init

# Or with Docker, from the repository root
docker compose --env-file .env -f infrastructure/docker-compose.yml run --rm --build backend python -m app.db.init
```

After changing a model in `backend/app/models/`, generate a migration, read it, and apply it:

```bash
alembic revision --autogenerate -m "describe the change"
python -m app.db.init
```

`alembic downgrade -1` undoes the latest migration. Undoing the first one deletes every table and its data.

OAuth tokens are encrypted with `TOKEN_ENCRYPTION_KEY`, which can stay empty until social accounts are connected. `.env.example` shows how to generate it. If it is lost, stored tokens cannot be recovered.

## Authentication

Set `JWT_SECRET_KEY` in `.env` to the output of `openssl rand -hex 32`, create the tables as above, and restart the backend. Until then the endpoints below return 503. Use a different key in each environment.

| Endpoint under `/api/v1/auth` | What it does |
| --- | --- |
| `POST /register` | Creates an account from `email`, `password` (12 to 128 characters), and optional `display_name` |
| `POST /login` | Returns an access token and sets the refresh token cookie |
| `GET /me` | Returns the current user. Needs `Authorization: Bearer <access token>` |
| `POST /refresh` | Exchanges the cookie for a new access token and a new cookie |
| `POST /logout` | Ends the session in the cookie, including its access tokens |

- Browser clients must send requests to `/login`, `/refresh`, and `/logout` with `credentials: "include"`, or the cookie is not stored or sent. Keep the access token in memory, not in local storage.
- Each refresh token works once, and using one again ends the session. Never send two refresh requests at the same time.
- Outside development, set `APP_ENV` to `staging` or `production`, so that the cookie is only sent over HTTPS. The frontend and API must share a site, such as `app.example.com` and `api.example.com`.
- Behind a reverse proxy, set Uvicorn's `FORWARDED_ALLOW_IPS` to the proxy's address. Otherwise all visitors share one rate limit.
- New users have the role `creator`. No endpoint grants `admin`; change `users.role` in the database.

## Creator profile and memories

Every endpoint needs `Authorization: Bearer <access token>` from `/api/v1/auth/login`, and only reaches the data of that user. Requests that contain a `user_id` or any other unknown field are refused.

| Endpoint under `/api/v1/creator` | What it does |
| --- | --- |
| `POST /profile` | Creates your profile. Each user has one, so a second gets 409 |
| `GET /profile` | Returns your profile, or 404 if there is none |
| `PUT /profile` | Replaces the whole profile. Optional fields that you leave out become empty |
| `DELETE /profile` | Permanently deletes the profile **and everything in it**: memories, content, campaigns, and connected accounts. The user account stays |
| `POST /memories` | Saves a memory |
| `GET /memories` | Lists memories, most recent first |
| `GET /memories/{id}` | Returns one memory |
| `PATCH /memories/{id}` | Changes only the given fields. Also archives and restores |
| `DELETE /memories/{id}` | Permanently deletes a memory |

The memory endpoints return 404 until you have a profile. Another creator's memory also gives 404, exactly like one that does not exist. All fields and limits are in the interactive documentation at `/docs`.

**Profile.** Only `name` is required:

```bash
curl -X POST http://localhost:8000/api/v1/creator/profile \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "name": "Nia Cooks",
    "niche": "Vegetarian cooking",
    "bio": "Weeknight recipes for people who are short on time.",
    "target_audience": "Working parents aged 25 to 40",
    "brand_voice": "Warm, practical, lightly humorous",
    "preferred_language": "en",
    "posting_frequency": "2 videos and 4 reels a week",
    "primary_platforms": ["youtube", "instagram"],
    "preferred_formats": ["video", "reel"],
    "content_goals": ["Reach 50,000 subscribers"],
    "topics_to_avoid": ["Crash diets"],
    "competitors": ["@another_cook", "https://www.youtube.com/@third"],
    "timezone": "Asia/Kolkata"
  }'
```

The response is the same profile with `id`, `user_id`, `created_at`, and `updated_at`. Platforms are `youtube` and `instagram`. Formats are `video`, `short`, `reel`, `post`, `carousel`, and `story`.

**Memories.** `kind` and `content` are required:

```bash
curl -X POST http://localhost:8000/api/v1/creator/memories \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "kind": "rejected_suggestion",
    "content": "Does not want titles written as questions.",
    "confidence": 0.9,
    "details": {"suggested_title": "Is this the best dal ever?"}
  }'
```

```json
{
  "id": "5b0c7c0e-3c55-4d0e-9b8e-0c7f6f1f4a52",
  "creator_profile_id": "b7f1c9b2-6a55-4f0c-8f43-1f2f0f6f3c11",
  "source_run_id": null,
  "kind": "rejected_suggestion",
  "source": "creator",
  "content": "Does not want titles written as questions.",
  "status": "active",
  "confidence": 0.9,
  "details": {"suggested_title": "Is this the best dal ever?"},
  "created_at": "2026-12-30T10:00:00Z",
  "updated_at": "2026-12-30T10:00:00Z"
}
```

| `kind` | Meaning |
| --- | --- |
| `preference` | What the creator prefers |
| `audience` | What the audience prefers |
| `style` | Brand voice |
| `goal` | What the creator wants to achieve |
| `past_content` | Something about earlier content |
| `accepted_suggestion`, `rejected_suggestion` | How the creator responded to a suggestion |
| `correction` | A correction the creator made to content |
| `performance_insight` | What worked or did not |
| `general` | Anything else |

- `source` is set by the server: `creator` for memories saved through the API, and later `agent`, with `source_run_id` naming the run.
- `GET /memories` takes `kind`, `status`, `q` (text to find in the content), `limit` (1 to 100, default 20), and `offset`. It returns `{"items": [...], "total": 42, "limit": 20, "offset": 0}`, where `total` counts all pages. Archived memories appear only with `status=archived`.
- Archive with `PATCH {"status": "archived"}`, and restore with `"active"`.
- `PATCH` replaces `details` as a whole.
- Search matches text, not meaning. Searching by meaning needs an embedding model, which has not been chosen.

## Language models

One provider is active at a time, chosen in `.env`. Restart the backend after a change.

| Provider | Settings | Text, JSON, streaming | Token counts | `/models` lists |
| --- | --- | --- | --- | --- |
| Google Gemini | `LLM_PROVIDER=gemini`, `GEMINI_API_KEY` | Yes | Yes | Models that generate text |
| OpenAI | `LLM_PROVIDER=openai`, `OPENAI_API_KEY` | Yes | Yes | All models, including those for images and speech |
| Ollama | `LLM_PROVIDER=ollama`, `OLLAMA_BASE_URL` | Yes | Usually | Installed models |

**Gemini:** create a key in [Google AI Studio](https://aistudio.google.com/apikey).

```bash
LLM_PROVIDER=gemini
LLM_MODEL=<a model from /models>
GEMINI_API_KEY=<your key>
```

**OpenAI:** create a key in the [OpenAI dashboard](https://platform.openai.com/api-keys).

```bash
LLM_PROVIDER=openai
LLM_MODEL=<a model from /models>
OPENAI_API_KEY=<your key>
```

Another service that offers the OpenAI Chat Completions API works too, with `OPENAI_BASE_URL=https://<host>/v1`. Whoever runs it receives your key and can read every prompt and answer, so do not send creators' data to a service you have no agreement with.

**Ollama:** install it from [ollama.com](https://ollama.com), start it, and download a model. No key is needed, and prompts stay on your machine.

```bash
ollama pull qwen3:1.7b
```

```bash
LLM_PROVIDER=ollama
LLM_MODEL=qwen3:1.7b
```

In Docker, the backend uses the Ollama of the machine that runs Docker. On Linux, Ollama must listen on more than localhost for that (`OLLAMA_HOST`).

The other settings are explained in `.env.example`: models that clients may choose, time limit, retries, output limit, and prices.

### Endpoints

All of them need `Authorization: Bearer <access token>`. Each user can generate 20 times a minute and 500 times a day.

| Endpoint under `/api/v1/llm` | What it does |
| --- | --- |
| `GET /health` | Says whether the provider answers and has the configured model |
| `GET /models` | Lists the provider's models, and which ones requests may use |
| `POST /generate` | Generates text |
| `POST /generate-json` | Generates JSON that matches your JSON Schema, or returns 502 |
| `POST /stream` | Generates text and sends it in pieces |

```bash
curl -X POST http://localhost:8000/api/v1/llm/generate \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "prompt": "Suggest a title for a video about lentil soup.",
    "system_prompt": "Answer with the title only.",
    "temperature": 0.7,
    "max_output_tokens": 500
  }'
```

```json
{
  "text": "Lentil Soup in 20 Minutes",
  "provider": "ollama",
  "model": "qwen3:1.7b",
  "usage": {"input_tokens": 31, "output_tokens": 9, "total_tokens": 40},
  "duration_ms": 812,
  "finish_reason": "stop",
  "request_id": "0d0f3c4e6b1b4f0f9d1f2a7c5e8b9a10",
  "provider_request_id": null,
  "estimated_cost_usd": null
}
```

Only `prompt` is required. `model` must be `LLM_MODEL` or in `LLM_ALLOWED_MODELS`. Some models refuse `temperature`. A `finish_reason` of `length` means that the answer was cut off at the output limit.

For JSON, add a schema. `$ref`, `pattern`, and `patternProperties` are not accepted:

```bash
curl -X POST http://localhost:8000/api/v1/llm/generate-json \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "prompt": "Suggest three titles for a video about lentil soup.",
    "json_schema": {
      "type": "object",
      "properties": {"titles": {"type": "array", "items": {"type": "string"}}},
      "required": ["titles"]
    }
  }'
```

The answer is in `data`, and everything else in `response`.

`/stream` takes the same body as `/generate` and sends server-sent events. Use `curl -N` to see them arrive:

```
event: chunk
data: {"text":"Lentil Soup"}

event: chunk
data: {"text":" in 20 Minutes"}

event: done
data: {"provider":"ollama","model":"qwen3:1.7b","usage":{...},"finish_reason":"stop",...}
```

If something goes wrong after the first piece, the last event is `error` instead of `done`.

### Tokens and costs

Every call writes a log line `LLM usage` with the provider, model, token counts, duration, and the ids of the user and the request. If the provider does not report the counts, `usage` is null and never estimated. This also applies to a stream that was interrupted, although the provider may charge for it.

`estimated_cost_usd` is null until you enter prices in `LLM_PRICING`, in US dollars per million tokens. The project contains no prices, because they change:

```bash
LLM_PRICING={"model-name": {"input": 0, "output": 0}}
```

### Security

- Keys belong in `.env`, which git ignores. They are never returned or logged.
- Prompts and answers are neither logged nor stored. Hosted providers do receive them, under their own terms.
- Clients cannot choose the provider or its address, and redirects are not followed.
- Clients can only use the models you allow, because prices differ widely.
- When a provider fails, clients get a general message. The log has the status and error code.

## Checks

```bash
# From backend/, with the virtual environment active
python -m pytest

# Also test the migrations, login, profiles, and memories against the PostgreSQL
# server in .env. This creates temporary databases and never touches the existing one
RUN_POSTGRES_TESTS=1 python -m pytest

# Send a few short prompts to the provider in .env, which may cost money.
# All other tests imitate the providers
RUN_LLM_TESTS=1 python -m pytest tests/test_llm_live.py

# From frontend/: type-check and production build
npm run build
```

## Layout

- `backend/`: FastAPI application and tests
- `frontend/`: React application
- `infrastructure/`: Docker Compose configuration
- `research/`: [research questions](research/research_questions.md) and [methodology](research/methodology.md)
