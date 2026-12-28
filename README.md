# Krikbuzz Live

A mobile-first, real-time cricket match centre with persistent score events, predictions, chat, and match-state-grounded Q&A.

## Architecture

- See [ARCHITECTURE.md](./ARCHITECTURE.md) for the system and data-model diagrams, realtime flow, and design trade-offs.
- `backend/`: FastAPI API and WebSocket service; SQLAlchemy persists users, matches, balls, predictions, and chat in PostgreSQL. The local development compose stack uses PostgreSQL and Redis.
- `frontend/`: React, Vite, TypeScript, and Tailwind client. The browser connects to the API over HTTP and the match feed over WebSocket.
- The backend defaults to one Uvicorn worker because its in-process hub and demo simulator are shared only inside that process. Configure `REDIS_URL` to enable Redis Pub/Sub fan-out when running multiple instances.
- Docker Compose uses local PostgreSQL by default; set `DATABASE_URL` to use a managed PostgreSQL database such as Neon. The backend uses asyncpg and normalizes `postgres://`/`postgresql://` and managed Neon/Supabase `sslmode` query options. For Python-only local development and tests, it can use SQLite.
- Set `LLM_API_KEY`, `LLM_BASE_URL`, and `LLM_MODEL` to use an OpenAI-compatible provider. Gemini can be configured through Google's OpenAI-compatible endpoint; use a model ID enabled for your API key. `GEMINI_API_KEY` alone is not read by this application. Without a configured provider, or when it is unavailable/rate-limited, deterministic local behavior remains available.
- LLM provider requests are capped at 12 per minute per backend process by default (`LLM_MAX_REQUESTS_PER_MINUTE`). Calls over the cap use the deterministic fallback without waiting, leaving headroom under a 15-RPM provider limit. This cap applies to commentary, Q&A classification, and chat moderation. Keep the demo simulator enabled if you want its score updates; it continues generating deliveries when an LLM request is skipped.
- The demo simulator generates a delivery every two seconds. Set `DEMO_SIMULATOR_ENABLED=false` only if you do not want those demo deliveries; this is independent of the LLM request cap.

## Run locally

```powershell
Copy-Item .env.example .env
docker compose up --build
```

The API is at `http://localhost:8000`, the web app at `http://localhost:5173`, and PostgreSQL at `localhost:5432`. The demo match and an admin user are seeded on startup; the development admin credentials are `admin@krikbuzz.local` / `AdminPass123!`. Override `ADMIN_EMAIL` and `ADMIN_PASSWORD` before deploying. Ordinary signups always receive the `fan` role.

To connect Docker Compose to Neon, set these values in the root `.env` (keep the database URL private):

```dotenv
DATABASE_URL=postgresql+asyncpg://USER:PASSWORD@YOUR-NEON-HOST/YOUR_DATABASE?sslmode=require
LLM_API_KEY=your-provider-api-key
LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
LLM_MODEL=your-enabled-gemini-model-id
```

Then recreate the backend with `docker compose up -d --build backend`. Check startup with `docker compose logs --tail=100 backend` and `curl https://YOUR-DOMAIN/api/health`. The app creates missing tables on startup, but does not copy existing SQLite records to Neon; back up and migrate existing data separately before switching production traffic.

For a Python-only development run:

```powershell
Set-Location backend
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Run contract tests from the workspace root with `python -m pytest tests -q`.

## HTTP and realtime contract

- `GET /api/health`
- `POST /api/auth/signup`, `POST /api/auth/login`
- `GET /api/matches`, `GET /api/matches/{id}/balls?since=N`
- `POST /api/matches/{id}/predictions`, `GET /api/matches/{id}/leaderboard`
- `POST /api/matches/{id}/chat`, `POST /api/matches/{id}/ask`
- `POST /api/matches/{id}/simulate` (admin only)
- `GET /ws?matchId={id}&since=N`

Ball and match-event sequence numbers increase monotonically per match. A prediction is unique per user, match, innings, and over; duplicates return HTTP 409. It locks when the first delivery of that over begins. When the over completes, exact-bucket predictions earn 10 points, adjacent buckets earn 3, and other predictions earn 0. Chat is limited to five messages per user in any 10-second window; moderated messages return HTTP 422 and are neither saved nor broadcast.

## Reconnect replay and ordering

The client retains its highest processed ball sequence and supplies it as `since` when it reconnects. The server subscribes the socket to the live hub, reads and sends every persisted ball with `seq > since` in ascending order, then delivers queued live events. Sequence numbers are unique across balls and match events, and the client deduplicates balls defensively. PostgreSQL is the durable source of replay. Redis Pub/Sub distributes live events across API instances when configured; Pub/Sub itself is not durable, so reconnect replay still comes from PostgreSQL.

## AI grounding and safety

Ball commentary is derived only from the newly recorded ball and is dispatched asynchronously so a slow or rate-limited model never delays the score broadcast. The Q&A path answers only from stored match and ball fields, including batter/bowler data when supplied, and explicitly refuses questions whose answers are absent from that evidence. The demo simulator does not supply batter/bowler names, so questions about the current batter require a live feed or submitted delivery data that includes those names. Configuring an LLM provider does not add missing match data. LLM-generated innings highlights are selected verbatim from three database-derived candidates, preventing fabricated statistics. Deterministic fallbacks preserve service when an LLM key is missing or the provider is unavailable. Chat moderation runs before persistence or broadcast.

## Production considerations and 100,000 fans

One process with one in-memory hub is appropriate for local development, not 100,000 concurrent fans. A single WebSocket process will run out of connection, memory, file-descriptor, and bandwidth capacity; per-client fan-out and synchronous database access can add latency, and Redis Pub/Sub can drop events during subscriber outages. At that scale, horizontally scale stateless API/WebSocket gateways behind a load balancer, use Redis (or a durable streaming service) for fan-out, partition/shard match streams, apply backpressure and bounded queues, and retain PostgreSQL as the source of truth for replay. Add connection admission limits, load tests, metrics, tracing, and multi-zone failure handling. Static assets should be served through a CDN; use read replicas/caching for high-volume scorecard reads. Validate capacity with realistic concurrent WebSocket and reconnect-storm tests before claiming a fan count.

## Deployment

`docker-compose.yml` is for local development. Example systemd and Nginx reverse-proxy configurations are in `deploy/`. For a public deployment, configure the frontend runtime `VITE_API_BASE_URL` and `VITE_WS_BASE_URL` to the HTTPS/WSS domain and set `CORS_ORIGINS` to the exact frontend origins. Configure `LLM_MAX_REQUESTS_PER_MINUTE` below the provider's per-minute limit, accounting for other services using the same project/key. Set `DEMO_SIMULATOR_ENABLED=false` only if automatic demo deliveries are not wanted. Configure TLS at the edge, use strong JWT/admin passwords, and never expose database or Redis ports publicly. Keep the backend at a single worker unless cross-instance fan-out is enabled and validated.
