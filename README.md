# CreatorOS

An autonomous multimodal multi-agent AI platform for YouTube and Instagram creators, featuring creator memory, trend research, video intelligence, content generation, and feedback-driven optimization.

**Status:** project foundation. The API has health, system, authentication, creator, language model, workflow, research, account, analytics, strategy, and video endpoints, and the frontend is a landing page with placeholder sections. Through the API, users can register, log in, describe themselves in a creator profile, save memories, and generate text with a language model. They can also upload videos, and start workflows of agents. One agent researches trends on YouTube and the web. Another explains how the creator's own videos and posts performed, once they connect an account. A third plans a content strategy and a calendar for a week from all of this. A fourth explains what is said and shown in an uploaded video. The connections to YouTube Analytics and Instagram have only been tested with imitated platforms so far. The rest of the database schema is in place, but nothing uses it yet.

## Stack

- **Backend:** Python 3.11+, FastAPI, SQLAlchemy, Alembic
- **Frontend:** React, TypeScript, Vite
- **Language models:** Google Gemini, OpenAI, or local models with Ollama
- **Agent orchestration:** LangGraph
- **Video:** FFmpeg
- **Infrastructure:** PostgreSQL with pgvector, Redis, Docker Compose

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

`alembic downgrade -1` undoes the latest migration. Undoing the first one deletes every table and its data, except the saved states of workflows. LangGraph manages those in the separate schema `langgraph`, which `python -m app.db.init` also creates.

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

Such a service may not support JSON Schemas. JSON requests to it therefore also have the schema in the prompt. If it refuses `json_schema` (400 or 422), the backend tries `json_object`, and then no format. Every answer is still checked against the schema.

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

## Agent workflows

`backend/app/agents/` runs agents in a [LangGraph](https://docs.langchain.com/oss/python/langgraph/overview) workflow. There are an example that returns the request, with the task type `echo`, and the agents for [trend research](#trend-research), [analytics](#analytics), [strategy](#strategy), and [videos](#video-intelligence).

All endpoints need `Authorization: Bearer <access token>` and a creator profile. Each user can start 10 workflows a minute and 200 a day. A workflow of another user gives 404, exactly like one that does not exist.

| Endpoint under `/api/v1/workflows` | What it does |
| --- | --- |
| `POST` | Starts a workflow and returns 202 at once. It runs in the background |
| `GET /{workflow_id}` | Returns the status, results, errors, and what needs approval |
| `GET /{workflow_id}/history` | Returns the steps so far, oldest first |
| `POST /{workflow_id}/resume` | Approves or rejects the next agent, and returns 202 at once |

```bash
curl -X POST http://localhost:8000/api/v1/workflows \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"user_request": "Lentil soup", "task_type": "echo"}'
```

Then ask for the `workflow_id` until the status is not `running` any more. It becomes `succeeded`, `failed`, `cancelled` (rejected), or `awaiting_approval`. In the last case, answer with the `approval_id` from `approval_request`:

```bash
curl -X POST http://localhost:8000/api/v1/workflows/$WORKFLOW_ID/resume \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"approval_id": "<from approval_request>", "approved": true, "comment": "Keep it short"}'
```

A decision that was already made, or that is about an earlier request, gets 409 and changes nothing.

### How a workflow runs

```
plan -> select_agent -> [wait_for_approval] -> run_agent -> next step ... -> finish
                                                 |    ^
                                                 v    |
                                              handle_error
```

- **Plan:** a list of tasks. For now it is always the one task that was asked for; a planner with several steps can be passed to `WorkflowExecutor`. Each agent gets the results of the earlier ones.
- **Agents:** the graph takes them from a registry, so adding one does not change it.
- **Approval:** an agent with `requires_approval` waits until the creator agrees. A rejection ends the workflow.
- **Errors:** temporary ones are retried up to the agent's `max_retries`, with a growing delay.
- **Records:** the workflow and each attempt of an agent are rows in `agent_runs`, and the steps are in `agent_events`.

### Recovery after a crash

The state is saved in PostgreSQL after every step, and a workflow that lost its worker continues by itself:

- A worker holds a lease of 90 seconds on each workflow it runs, and renews it every 20. Times are measured by the database, so the clocks of the machines do not matter.
- Every worker looks for expired leases every 30 seconds. So a workflow continues within about two minutes after a crash, and within 30 seconds after an orderly shutdown, which gives the leases back.
- Only one worker can take a lease. One that cannot renew its lease stops its agent before it expires. One that wakes up too late, such as a suspended machine, can no longer save anything.
- Finished steps do not run again. The step that was cut off does, and this counts as one of the agent's attempts. When none are left, the workflow fails.

**Resuming a workflow is not the same as repeating what an agent did in the outside world.** Within our database, a step is either finished or not. But if an agent was cut off while it published a video, nobody here can know whether the video is online. Resuming is always safe for the workflow, while running that agent again could publish twice. Therefore:

- After an interruption, an agent with `requires_approval` does not simply run again. The creator is asked once more, with `may_have_run` set to true, and should check first.
- An agent that changes something elsewhere must send its `task_id` as an idempotency key, or use it to look up whether the change was made. It stays the same in every attempt. Only this can fully rule out a repetition, for example when a suspended machine wakes up in the middle of a request.

### Adding an agent

Register it in `create_registry` in `backend/app/main.py`:

```python
class TitleAgent(BaseAgent):
    agent_name = "title_writer"
    description = "Suggests a title."
    capabilities = frozenset({"writing"})
    task_types = frozenset({"title"})

    async def execute(self, task: AgentTask, context: AgentContext) -> AgentResult:
        response = await context.services.llm.generate_text(
            task.user_request, user_id=context.user_id
        )
        context.record_llm_call(task.user_request, response)
        return AgentResult(output={"title": response.text})
```

## Trend research

The agent `trend_research` finds out what is popular in the creator's niche, what competitors publish, and which videos the creator could make. It uses the creator's profile and their 30 most recent active memories.

### Setup

| Variable in `.env` | Needed for |
| --- | --- |
| `JWT_SECRET_KEY` | Logging in, without which no workflow can be started. See [Authentication](#authentication) |
| `LLM_PROVIDER`, `LLM_MODEL`, and the provider's key | Every run. See [Language models](#language-models) |
| `LLM_MAX_OUTPUT_TOKENS` | Set it to 8192. A full report needs 2000 to 2500 tokens in English and more in other languages, and models that think first need room for that too. The default of 2048 can cut it off, which ends the workflow with an error |
| `YOUTUBE_API_KEY` | Research on YouTube. Enable the YouTube Data API v3 in the [Google Cloud console](https://console.cloud.google.com/), create a key, and restrict it to that API |
| `YOUTUBE_CROSS_CHANNEL_APPROVED` | Research on YouTube in staging and production. Read [YouTube's rules](#youtubes-rules) first |
| `YOUTUBE_RETENTION_DAYS` | Optional. When YouTube's data is removed from reports: 28 by default, and at most 29 |
| `TAVILY_API_KEY` | Research on the web, with a key from [Tavily](https://app.tavily.com) |

At least one of the two research keys is needed. If one is missing or its service fails, the report uses the other, and says so in `limitations`. Nothing is made up instead.

With Ollama, the prompt is about 12,000 tokens, so set `OLLAMA_CONTEXT_LENGTH` to 32768, or it can be cut off without an error. Local models may also need more than the 60 seconds of `LLM_TIMEOUT_SECONDS`. The whole agent has 300.

### Use

```bash
curl -X POST http://localhost:8000/api/v1/workflows \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"user_request": "Which AI tools should I cover next?", "task_type": "trend_research"}'
```

When the workflow has succeeded, `final_result` has:

- `summary`, `trends`, `formats`, `competitor_patterns`, `ideas`, and `audience_signals`. Each finding names its `evidence`, such as `["s3", "s8"]`.
- `suggested_keywords`: suggestions of the model, **without evidence**.
- `limitations`: which sources were missing, and how many findings were left out.
- `report_id`, for the sources behind the labels:

```bash
curl http://localhost:8000/api/v1/research/reports/$REPORT_ID -H "Authorization: Bearer $TOKEN"
```

Each source has its `url`, `title`, and `retrieved_at`. Videos also have `statistics`, exactly as YouTube gave them at that time. Pages have a `domain` and a `snippet`, and their `published_at` is Tavily's estimate. A source of YouTube whose time is over has only `"expired": true`.

### How it works

1. The model chooses up to 3 searches.
2. YouTube returns up to 10 videos of the last 30 days for each, and the latest 5 videos of up to 5 competitors from the profile. Competitors can be handles or YouTube URLs with `/@name`, `/channel/`, or `/user/`. Plain handles are skipped if the profile lists `primary_platforms` without YouTube, because the same handle can belong to someone else there. The result lists who was not found.
3. Tavily returns up to 5 web pages for each search. Pages of YouTube are left out.
4. The model describes what it sees. A finding is dropped if it names no source that was really found, repeats a source's whole title or exact counts, or contains a link.

What to keep in mind:

- **Evidence means that the source exists, not that it proves the finding.** The model can misread a source. Check before you rely on it.
- The model sees titles, tags, snippets, lengths, dates, and counts, but neither the videos nor whole pages.
- By default, YouTube allows 100 searches a day for the whole project, not for each creator. One run uses up to 3, so each creator can do 5 runs a day. Repeated attempts count too.
- The searches go to YouTube and Tavily. [Tavily's terms](https://www.tavily.com/terms) allow it to train models with them. The model is told to leave out private details, but this is not checked.

### Comparing with and without memory

Add `"agent_name": "trend_research_without_memory"` to the request. The two agents share all code, instructions, limits, and the form of the result. The only difference is that this one does not read memories, and tests compare every request that they send. Whether memories make the result better is an open question ([RQ2](research/research_questions.md)): no experiment has been run.

For an experiment, keep `LLM_MODEL` and the other settings fixed, and start both at nearly the same time, since YouTube and the web change. The searches can differ, because memories influence them. That is part of the effect being measured. `agent_runs` records the model, instructions, tokens, cost, and times of each attempt.

### YouTube's rules

This is a reading of the [developer policies](https://developers.google.com/youtube/terms/developer-policies) of 2026-11-06, not legal advice, and **not a statement that CreatorOS complies**. Read them yourself before offering this to others.

| The policies say | State |
| --- | --- |
| Data of different content owners must not be combined ("Data Aggregation") | **Open.** This agent looks at many channels at once. [Additional policies](https://developers.google.com/youtube/terms/derived-metrics-policy) allow some analysis like this, such as categorizing content, but only for those who applied and were accepted. Until you set `YOUTUBE_CROSS_CHANNEL_APPROVED=true`, staging and production do not use YouTube. Development does, for your own tests, and the policies apply there too |
| Public data must be deleted or refreshed within 30 days | It is only in the `sources` of the report, and is removed after `YOUTUBE_RETENTION_DAYS` while the backend runs. Until then it is also in your database backups. The report's own text stays: whole titles and exact counts are filtered out of it, but a paraphrase or a rounded number is not |
| No metrics may be calculated from the data | None are. Counts are passed on as they are |
| No data may be obtained by scraping | Only the official API is used, and web search leaves out YouTube |
| Users must accept a privacy policy with certain contents, and terms that link to YouTube's | **Missing** |
| YouTube must be shown as the source of its content, following its branding guidelines | **Missing**, as there is no page for reports yet. Each source has its `provider` |

To apply, fill in the [Audit and Quota Extension form](https://developers.google.com/youtube/v3/guides/quota_and_compliance_audits), with the use case "Analytics & Reporting". Describe that a language model reads the data. The policies do not mention this case, so ask whether it is accepted. The same form is the way to more than 100 searches a day.

### Adding a source

Subclass `ResearchProvider` in `backend/app/research/providers/`, and add it to `create_providers` in `backend/app/research/service.py`. The agent does not change. Check the service's terms first: reports store what it returns, which for example the standard terms of the Brave Search API forbid.

## Analytics

The agent `analytics` explains how the creator's own videos and posts performed, and what to improve. Creators first connect their YouTube channel or their professional Instagram account.

**No real account has been connected yet.** The tests imitate both platforms. Against the real ones, only requests with invalid credentials were made, to see that refusals are understood. Expect that details need fixing with the first real account, above all for Instagram, whose documentation contradicts itself in places.

### Setup

Besides `JWT_SECRET_KEY` and a language model, as for [trend research](#trend-research), set:

| Variable in `.env` | What it is |
| --- | --- |
| `TOKEN_ENCRYPTION_KEY` | Encrypts the platforms' tokens in the database. `.env.example` has the command that creates one. If you lose or change it, everyone has to connect their accounts again |
| `API_PUBLIC_URL` | Where browsers reach this API, `http://localhost:8000` by default. It must use HTTPS in staging and production |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | For YouTube |
| `INSTAGRAM_CLIENT_ID`, `INSTAGRAM_CLIENT_SECRET` | For Instagram |
| `YOUTUBE_DERIVED_METRICS_APPROVED` | Read [Rules for connected accounts](#rules-for-connected-accounts) first |

One platform is enough. Then run `python -m app.db.init` once, because this feature has a migration, and restart the backend.

**YouTube**, in the [Google Cloud console](https://console.cloud.google.com/):

1. Enable the **YouTube Analytics API** and the **YouTube Data API v3**.
2. Set up the OAuth consent screen with these two scopes, and add yourself as a test user:

   | Scope | Used for |
   | --- | --- |
   | `https://www.googleapis.com/auth/yt-analytics.readonly` | The numbers. Revenue has a scope of its own, which is not requested |
   | `https://www.googleapis.com/auth/youtube.readonly` | Which channel it is, and the titles of its videos |

3. Create an OAuth client of the type "Web application", with the redirect URI `<API_PUBLIC_URL>/api/v1/accounts/youtube/callback`.

While the consent screen is in the state "Testing", only test users can connect, and Google ends their access after 7 days. Anyone else needs Google's verification of the app.

**Instagram**, in the [Meta app dashboard](https://developers.facebook.com/apps/):

1. Create an app of the type "Business", and add Instagram with **Instagram Login**. No Facebook Page is needed.
2. Copy the ID and secret of the **Instagram** app, not those of the Meta app.
3. Register the redirect URI `<API_PUBLIC_URL>/api/v1/accounts/instagram/callback`. Meta may insist on HTTPS, for which a tunnel to your machine can help.
4. The permissions are `instagram_business_basic` and `instagram_business_manage_insights`. For accounts that you own or manage and have added to the app, Standard Access is enough. All others need Advanced Access, with App Review and Business Verification.

Only professional accounts, business or creator, have insights.

### Connecting an account

| Endpoint under `/api/v1/accounts` | What it does |
| --- | --- |
| `POST /{platform}/connect` | With `{"agree_to_analysis": true}`, returns the `authorization_url` where the creator gives access. `platform` is `youtube` or `instagram` |
| `GET /{platform}/callback` | Where the platform sends the browser back. It stores the account |
| `GET` | Lists the connected accounts. With the status `expired`, the creator has to connect again |
| `DELETE /{account_id}` | Deletes the account, its tokens, its imported content and metrics, and its data in reports. Google then also ends the access. For Instagram, the creator has to do that in the app's settings, which `"access_revoked": false` tells |

Both steps must happen in the same browser, because a cookie proves that nobody else finishes the connection. There is no page for this in the frontend yet. Until then, use `http://localhost:8000/docs`: log in, authorize with the token, call `connect` there, and open the returned address in the same browser. With `API_PUBLIC_URL` on another host, open `/docs` on that host. From a frontend, send the request with `credentials: "include"`.

Deleting a profile deletes the same data, but does not end the access on the platforms. Disconnect the accounts first.

### Use

```bash
curl -X POST http://localhost:8000/api/v1/workflows \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"user_request": "Which topics worked best last month?", "task_type": "analytics"}'
```

The period comes from the request: 28 days unless it says otherwise, and at most a year. It is compared with the equally long time before. When the workflow has succeeded, `final_result` has:

- `summary`, `patterns`, and `recommendations`, written by the model, each with its `evidence`, such as `["d7"]`.
- `topics` and `rankings`, calculated by the application.
- `limitations`, and `open_questions` that the data cannot answer.
- `report_id`, for the numbers behind the labels:

```bash
curl http://localhost:8000/api/v1/analytics/reports/$REPORT_ID -H "Authorization: Bearer $TOKEN"
```

In `data`, `raw` holds what the platform reported and `calculated` what CreatorOS calculated from it. `metrics` and `calculations` in the same answer explain every name. A value that the platform did not report is missing, and never zero.

Each creator can do 20 runs a day. To compare with and without memory, use the task type `analytics_without_memory`, or add `"agent_name": "analytics_without_memory"` to the request. Both get the same data and instructions, and only the last of the three model calls sees memories. No experiment has been run.

### How the numbers are made

| | YouTube | Instagram |
| --- | --- | --- |
| Source | YouTube Analytics API v2, never the public counts | Instagram API with Instagram Login, v27.0 |
| Covers | The channel, the latest 40 videos, and the 20 with the most views in the period | The latest 40 posts of both periods |
| Values | For each period, and in total | **Only totals** since a post was published |
| Metrics | Views, engaged views, minutes watched, average view duration and percentage, likes, comments, shares, subscribers gained and lost | Reach, views, likes, comments, shares, saves, total interactions, as far as a post type has them |
| Ranked by | Engaged views | Reach |
| Engagement rate | 100 × (likes + comments + shares) ÷ **engaged views** | 100 × (likes + comments + shares + saves) ÷ **reach** |
| Delay | Up to 3 days | Up to 2 days |

- The two engagement rates are different things. Accounts are analyzed separately, and statements that compare them are dropped.
- YouTube changed what a view is, for Shorts in 2025 and for all videos in 2026. If the time includes such a change, views and minutes watched are not compared. Engaged views kept their meaning.
- The rate of a group is that of all its content together. A missing part or a denominator of zero means that there is no rate, and an increase from zero has no percentage.
- Rankings leave out content that is less than 7 days old. "Declining" are videos that were public during both whole periods.
- For Instagram, the change over time comes from comparing with the last stored measurement, so it needs more than one analysis.

The model never writes numbers. Texts are dropped if they contain any, other than small ones in advice or those from the request or a title. The same goes for whole titles, links, and texts without evidence. What this cannot catch: numbers in words, such as "twice as many", and wrong conclusions from real data.

### Rules for connected accounts

This is a reading of YouTube's [developer policies](https://developers.google.com/youtube/terms/developer-policies), not legal advice, and **not a statement that CreatorOS complies**. Meta's platform terms have not been checked in the same way: do that before you connect accounts of others.

| The policies say | State |
| --- | --- |
| Metrics may be calculated from YouTube's data only after accepting [additional policies](https://developers.google.com/youtube/terms/derived-metrics-policy) | **Open.** Rates, averages, and changes are such metrics. Until you set `YOUTUBE_DERIVED_METRICS_APPROVED=true`, staging and production leave them out, and only sort the videos. Development calculates them for your own tests, and the policies apply there too |
| Every 30 days, check that the authorization is still valid and that videos still exist | Done after 24 days without an analysis. What cannot be confirmed is deleted after 28 days. This needs a running backend |
| After a creator removes the access, delete the data | At once with `DELETE`. If the creator removes it in their Google account, only the next analysis or check notices, and the data is deleted 28 days after the last confirmed access |
| Titles and similar data must be refreshed or deleted within 30 days | Reports lose YouTube's data after `YOUTUBE_RETENTION_DAYS`. Backups are your responsibility |
| Users must accept a privacy policy that explains how to remove the access in the [Google security settings](https://security.google.com/settings/security/permissions) | **Missing** |

The configured language model receives the numbers and the titles. Unless it runs locally, they go to its provider, which the creator should know before they agree.

### Not included

Revenue, demographics, traffic sources, live streams as a type of their own, Instagram stories, and Instagram's insights about whole accounts. Reach and Instagram's total interactions are only in reports, since `content_metrics` has no column for them. Instagram's average watch time is left out because its unit is not documented.

## Strategy

The agent `strategy` plans what a creator should make: a content strategy, and a calendar for the seven days from tomorrow. It uses what is stored already, asks no platform, and starts no other agent. **It publishes nothing**, and creates no content items: the calendar is a suggestion.

It has only been tested with an imitated language model. How good the strategies of a real one are, and how many of its suggestions the checks below leave out, is unknown.

### Setup

It needs `JWT_SECRET_KEY` and a language model, as for [trend research](#trend-research), with the same recommendation of 8192 for `LLM_MAX_OUTPUT_TOKENS`. There is no new variable. Run `python -m app.db.init` once, because this feature has a migration, and restart the backend.

The result is only as specific as its data. For a good one, fill in the profile, and run trend research and analytics first. At least one field of the profile besides the name, a memory, or a report is needed.

### Use

| Endpoint under `/api/v1/strategy` | What it does |
| --- | --- |
| `POST /generate` | Starts the workflow and returns 202 with its `workflow_id` at once. The body can have a `user_request` and an `agent_name`, and may be `{}` |
| `GET /reports` | Lists your strategies, most recent first, with `limit` (1 to 100, default 20) and `offset` |
| `GET /reports/{report_id}` | Returns one strategy with the evidence behind it |

```bash
curl -X POST http://localhost:8000/api/v1/strategy/generate \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"user_request": "Help me reach more working parents"}'

# How it goes, and the strategy in final_result once it has succeeded
curl http://localhost:8000/api/v1/workflows/$WORKFLOW_ID -H "Authorization: Bearer $TOKEN"

curl http://localhost:8000/api/v1/strategy/reports/$REPORT_ID -H "Authorization: Bearer $TOKEN"
```

It counts towards the same limits as all [workflows](#agent-workflows), and `/api/v1/workflows` with the task type `strategy` does the same.

A strategy has `summary`, `audience`, `pillars`, `formats`, `trending_topics`, `competitor_patterns`, `posting_frequency`, `platform_recommendations`, `growth_opportunities`, and `calendar`. Besides them:

- `missing_data` says what did not exist, such as analytics of a platform. `limitations` says what restricts the rest, and how many suggestions were left out.
- `days_without_content` lists the days without an entry.
- `used_reports` lists the reports that it used, and which agents wrote them.

### What a suggestion is based on

All texts are suggestions of the model. Each names its `evidence`, and the application derives the `basis` from that:

| Label | `basis` | What it is |
| --- | --- | --- |
| `p1` | `profile` | What the creator wrote in a field of the profile |
| `t1` | `public_research` | A finding from the 3 latest trend reports of the last 30 days, with its sources. A model wrote it |
| `d1` | `own_data` | Numbers from the newest analytics report about each account, and stored totals of up to 20 older videos and posts |
| none | `memory` | One of the 30 most recent active memories, by its id in `memory_ids` |

In a report, `evidence` shows what the labels stand for. The data is read from where it is kept, and never copied. So when an account is disconnected, or YouTube's data expires, it is gone from strategies too.

The application decides these things, and not the model:

- **What is kept.** Suggestions are dropped if they have no real evidence, contain numbers other than small ones in advice, repeat a title or a memory, or mix the data of several accounts. Trending topics need a researched trend, and competitor patterns a finding about competitors.
- **The calendar.** Dates follow the time zone of the profile. An entry needs a pillar of the strategy and a format that the platform has. Topics that share half of their words with an earlier one are dropped.
- **When to post.** `posting_time` is set only if the creator's own posts show it: at least 5 posts in each of two times of day of 3 hours, with a median at least 20 % above all others. Only posts that were at least 7 days old when they were measured count, and on YouTube only those published in the analyzed period. Most creators do not have that many, so it is usually null. Even then it shows what happened, not that the time was the reason.

What the checks cannot do: tell whether the evidence proves a suggestion, or recognize numbers in words. Unfounded claims such as "this is trending", and times to post within texts, are found by their usual English words only.

### Comparing with and without memory

Send `"agent_name": "strategy_without_memory"`. Tests compare the whole requests of both agents: they differ only in the memories, as long as the model answers the first request in the same way. For a fair comparison:

- Start both right after each other, and check that `used_reports` is the same in both.
- Reports of `trend_research` and `analytics` were influenced by memories themselves, and both agents get them. To rule that out, create the reports with `trend_research_without_memory` and `analytics_without_memory`.

No experiment has been run ([RQ2](research/research_questions.md)).

### Rules of the platforms

A strategy uses findings about public videos and the creator's own numbers together. [YouTube's rules](#youtubes-rules) and the [rules for connected accounts](#rules-for-connected-accounts) apply here too, with the same open points. The model gets the findings, but not the titles and counts of others. Without `YOUTUBE_DERIVED_METRICS_APPROVED`, staging and production leave out everything calculated from YouTube's numbers, also times to post.

## Video intelligence

Creators upload a video, and the agent `video_intelligence` explains what is said and shown in it. It finds no highlights to cut, makes no clips, and publishes nothing.

It has only been tested with real FFmpeg and **imitated services**. How good the results of real models are is unknown.

### Setup

Besides `JWT_SECRET_KEY` and a [language model](#language-models), it needs FFmpeg (`brew install ffmpeg` or `apt install ffmpeg`; the Docker image has it) and at least one of these. Then run `python -m app.db.init` once, because this feature has a migration, and restart the backend.

| Variable in `.env` | What it is |
| --- | --- |
| `VISION_MODEL` | A model of `LLM_PROVIDER` that understands pictures. **Check that it does:** some services ignore pictures without an error, and the model then invents what it sees |
| `TRANSCRIPTION_MODEL`, `TRANSCRIPTION_API_KEY` | Speech recognition, for example OpenAI's `gpt-transcribe` |
| `TRANSCRIPTION_BASE_URL` | Another server with OpenAI's API for transcriptions, such as one for Whisper on your own machine. That one needs no key |
| `TRANSCRIPTION_FORMAT` | `json` works with every model. The sound is cut at pauses into parts of up to 25 seconds, and each part has one time. `verbose_json` has the more exact times of Whisper, and `diarized_json` also tells speakers apart |

On OpenAI's own service, only `whisper-1` and `gpt-4o-transcribe-diarize` support the last two formats, and [both end on 2027-02-26](https://developers.openai.com/api/docs/deprecations). `gpt-transcribe` supports only `json`, so with it, `speakers` is always null.

The limits for size, length, space, and pictures are in `.env.example`. By default, a video can have 500 MB and 30 minutes, and at most 60 pictures of it are looked at. For long videos, `LLM_MAX_OUTPUT_TOKENS` should be 8192.

### Use

| Endpoint under `/api/v1/videos` | What it does |
| --- | --- |
| `GET /options` | Returns the limits, what can be analyzed, and the `external_services` |
| `POST ?platform=youtube` | Uploads a video: the body is the file itself, not a form. MP4, MOV, WebM, and MKV |
| `GET`, `GET /{video_id}` | Lists your videos, or returns one |
| `DELETE /{video_id}` | Deletes the file, its transcript, and its analyses for good |
| `POST /{video_id}/analysis` | Starts the analysis and returns 202 with its `workflow_id` at once |
| `GET /{video_id}/analysis` | Returns the last finished analysis |

```bash
curl -X POST "http://localhost:8000/api/v1/videos?platform=youtube" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/octet-stream" \
  -H "Video-Title: Lentil%20soup" --data-binary @soup.mp4

curl -X POST http://localhost:8000/api/v1/videos/$VIDEO_ID/analysis \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"agree_to_external_processing": true}'

# How it goes, and then what was found
curl http://localhost:8000/api/v1/workflows/$WORKFLOW_ID -H "Authorization: Bearer $TOKEN"
curl http://localhost:8000/api/v1/videos/$VIDEO_ID/analysis -H "Authorization: Bearer $TOKEN"
```

`curl --data-binary` reads the whole file into memory first. For large ones, use `-T soup.mp4 -X POST`.

`transcript` and `frames` hold what was recognized, with times in seconds. `result` has `summary`, `topics`, `category`, `key_moments`, and `speakers`, whose `evidence` names these observations: `a3` is a part of the speech, and `v7` a picture. `speech` and `pictures` say whether each was analyzed, and `limitations` what is missing.

Each creator can upload 30 videos an hour and do 20 analyses a day. Repeating an analysis replaces the last one.

### Where videos go

- **The file never leaves the server.** An analysis sends its sound to the transcription service, single pictures to the vision model, and the transcript and descriptions to the language model.
- `external_services` lists the hosts outside this machine that get any of this. The creator must agree once for each video. If you configure another service, they are asked again. With Ollama and a transcription server on this machine, the list is empty and nothing leaves it.
- What was said and shown is only in `video_analyses`. Workflows, recorded prompts, and logs do not have it. Deleting a video or the profile deletes it, but not what external services received.
- Files are not encrypted. Protect the disk or volume that holds `MEDIA_PATH`, and its backups. Several workers must share the same one.

### How reliable it is

- The application drops texts without evidence, quotes and times that are not in the video, and links. Times of key moments come from their evidence. It cannot check whether an observation really proves a text.
- Speech recognition and vision models make mistakes, and can also invent things. Silence is not sent, because models tend to hear words in it.
- One picture every 5 seconds or more is looked at. What happens in between, and sounds that are not speech, are missing.
- The cost of a run is unknown as soon as something was transcribed, because these services do not all report tokens.
- Videos that do not say how long they are, such as recordings made in a browser, are refused.

To compare with the transcript alone ([RQ1](research/research_questions.md)), send `"agent_name": "video_intelligence_transcript_only"`, and read its result with `?agent_name=video_intelligence_transcript_only`. No experiment has been run.

## Checks

```bash
# From backend/, with the virtual environment active
python -m pytest

# Also test the migrations, login, profiles, memories, workflows, research, analytics, strategies, and videos against the PostgreSQL
# server in .env. This creates temporary databases and never touches the existing one
RUN_POSTGRES_TESTS=1 python -m pytest

# Send a few short prompts to the provider in .env, which may cost money.
# All other tests imitate the providers
RUN_LLM_TESTS=1 python -m pytest tests/test_llm_live.py

# Send one search to YouTube with the key in .env
RUN_YOUTUBE_TESTS=1 python -m pytest tests/test_youtube_live.py

# Send one search to Tavily with the key in .env
RUN_WEB_TESTS=1 python -m pytest tests/test_web_live.py

# From frontend/: type-check and production build
npm run build
```

## Layout

- `backend/`: FastAPI application and tests
- `frontend/`: React application
- `infrastructure/`: Docker Compose configuration
- `research/`: [research questions](research/research_questions.md) and [methodology](research/methodology.md)
