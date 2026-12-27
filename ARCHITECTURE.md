# Krikbuzz Live Architecture

## System diagram

```mermaid
flowchart LR
    Browser["React + Vite client<br/>PWA, offline scorecard"]
    Edge["Nginx / TLS reverse proxy"]
    API["FastAPI<br/>HTTP + WebSocket"]
    DB[("PostgreSQL<br/>authoritative state + replay")]
    Hub["LocalHub<br/>per-match queues + locks"]
    Redis[("Optional Redis Pub/Sub")]
    LLM["OpenAI-compatible LLM<br/>optional"]
    Simulator["Demo simulator"]

    Browser -->|"HTTP /api/*"| Edge
    Browser <-->|"WS /ws?matchId&since"| Edge
    Edge --> API
    API --> DB
    API --> Hub
    Hub -->|"live fan-out"| API
    API <-->|"publish / subscribe when REDIS_URL is set"| Redis
    Simulator --> API
    API -.->|"async commentary, Q&A classification,<br/>moderation, grounded highlights"| LLM
```

For local development, Docker Compose runs the database, Redis, API, and frontend. The API defaults to one Uvicorn worker: its locks, connection queues, and demo simulator are process-local. Redis can distribute live events between instances, but it does not replace the database or make process-local locks distributed.

## Request and event flow

1. A ball is recorded through the admin simulation endpoint or the demo loop. The service locks the match row, computes legal-ball state, updates the current innings snapshot, assigns a match-wide sequence number, and writes the ball in one database transaction.
2. Once committed, the flattened `ball` event is dispatched to local WebSocket queues and, if configured, published to Redis. A background task writes factual fallback commentary immediately; optional LLM work cannot block the ball response or initial commentary.
3. Closing an over scores its predictions and emits `over_scored`. Closing an innings stores its totals/highlights and emits `innings_summary` (with `innings_start` for the next innings). Sequence numbers are shared by balls and these match events.
4. Clients reconnect with their last processed ball sequence in `since`. The server subscribes first, then replays persisted balls with a greater sequence in ascending order, and finally drains queued live events. The client deduplicates ball events by sequence. PostgreSQL is the durable replay source; Redis Pub/Sub is transient.
5. HTTP Q&A selects from supported match-data intents and formats the response from stored values. Unanswerable or unavailable facts are explicitly refused. An LLM may classify the question, but does not supply the factual answer.

## Data model

```mermaid
erDiagram
    USER ||--o{ PREDICTION : submits
    USER ||--o{ CHAT_MESSAGE : writes
    MATCH ||--o{ INNINGS_RECORD : contains
    MATCH ||--o{ BALL : records
    MATCH ||--o{ MATCH_EVENT : sequences
    MATCH ||--o{ PREDICTION : receives
    MATCH ||--o{ CHAT_MESSAGE : contains

    USER {
        int id PK
        string email UK
        string display_name
        string password_hash
        string role
    }
    MATCH {
        string id PK
        string team_a
        string team_b
        int current_innings
        int score
        int wickets
        int legal_balls
        int next_seq
    }
    INNINGS_RECORD {
        int id PK
        string match_id FK
        int number
        int score
        int wickets
        int legal_balls
        string status
        json highlights
    }
    BALL {
        int id PK
        string match_id FK
        int seq
        int innings
        int over_number
        int ball_in_over
        int runs_bat
        int extras
        boolean legal
        boolean wicket
    }
    MATCH_EVENT {
        int id PK
        string match_id FK
        int seq
        string event_type
        json payload
    }
    PREDICTION {
        int id PK
        string match_id FK
        int user_id FK
        int innings
        int over_number
        string bucket
        int points
        boolean scored
    }
    CHAT_MESSAGE {
        int id PK
        string match_id FK
        int user_id FK
        int seq
        string message
        datetime created_at
    }
```

`Ball` and `MatchEvent` have separate tables but share the `Match.next_seq` allocator; each table enforces uniqueness for `(match_id, seq)`. `InningsRecord` preserves completed innings while `Match` holds current innings counters. `Prediction` has a unique constraint on `(match_id, user_id, innings, over_number)`. A bucket is scored when that over completes: exact earns 10, adjacent earns 3, and all other choices earn 0.

## Trade-offs and limits

| Choice | Benefit | Cost / limitation |
| --- | --- | --- |
| PostgreSQL is authoritative; the service persists each delivery | Reliable sequence assignment and replay after reconnect/restart | A write transaction per event can become a database bottleneck at high delivery or chat rates |
| Snapshot counters on `Match`/`InningsRecord` plus persisted `Ball` rows | Fast current score reads and reconstructable ball-by-ball scorecard | Snapshot and event updates must remain in the same transaction; schema changes need migrations |
| One local hub and one Uvicorn worker by default | Simple low-latency fan-out and correct in-process locking | One process is not horizontally scalable; multiple workers without Redis can miss live events and have independent simulators |
| Optional Redis Pub/Sub | Straightforward cross-instance live fan-out | Pub/Sub is not durable, offers no replay, and does not coordinate the database lock across workers |
| Subscribe-before-replay WebSocket handoff | Captures events committed while the replay query is in progress | Per-client queues are currently unbounded; a slow consumer can consume memory. Production needs bounded queues/backpressure and reconnect-on-overflow |
| Deterministic match-derived Q&A/commentary fallbacks | The feature remains available without an LLM and avoids invented score values | Commentary is intentionally simple; player-level stats are only answerable if recorded in ball data |
| LLM moderation with deterministic fallback | Adds semantic moderation when configured without making the provider mandatory | No automated moderation is perfect; production should add human reporting/review, audit policy, and rate-limit controls |
| Synthetic continuously running `demo` fixture | Reliable demo without an external score provider | It is not a real match feed and should be disabled/replaced for a production score source |
| `create_all` at startup for the challenge app | Minimal local setup | Not a production migration strategy; use versioned migrations and a controlled deployment step |

At 100,000 concurrent fans, a single API process, per-connection queues, database writes, and outbound bandwidth are likely bottlenecks. A production design would horizontally scale WebSocket gateways, use Redis or a durable streaming layer for fan-out, bound queues, place static assets behind a CDN, tune/partition data access, and validate reconnect storms and sustained fan-out with load tests. Pub/Sub alone should not be treated as a durable event log.
