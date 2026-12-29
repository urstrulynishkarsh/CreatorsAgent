# CreatorOS

An autonomous multimodal multi-agent AI platform for YouTube and Instagram creators, featuring creator memory, trend research, video intelligence, content generation, and feedback-driven optimization.

**Status:** project foundation. The API has health endpoints and the frontend is a landing page with placeholder sections. There are no agents and no database schema yet.

## Stack

- **Backend:** Python 3.11+, FastAPI
- **Frontend:** React, TypeScript, Vite
- **Infrastructure:** PostgreSQL, Redis, Docker Compose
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
| http://localhost:8000/ready | Can the API reach PostgreSQL and Redis? Returns 503 if not |

Press Ctrl+C to stop. To remove the containers but keep the data:

```bash
docker compose --env-file .env -f infrastructure/docker-compose.yml down
```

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

## Checks

```bash
# From backend/, with the virtual environment active
python -m pytest

# From frontend/: type-check and production build
npm run build
```

## Layout

- `backend/`: FastAPI application and tests
- `frontend/`: React application
- `infrastructure/`: Docker Compose configuration
- `research/`: [research questions](research/research_questions.md) and [methodology](research/methodology.md)
