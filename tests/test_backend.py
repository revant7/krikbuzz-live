import time
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from backend.app.db import normalize_database_url
from backend.app.main import create_app


@pytest.fixture()
def client(monkeypatch):
    for key in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        monkeypatch.delenv(key, raising=False)
    app = create_app("sqlite+aiosqlite:///:memory:", simulator_enabled=False)
    with TestClient(app) as test_client:
        yield test_client


def signup(client, email, name):
    response = client.post(
        "/api/auth/signup",
        json={"email": email, "password": "test-password", "name": name},
    )
    assert response.status_code == 201
    return response.json()


def login(client, email="fan@krikbuzz.local", password="FanPass123!"):
    response = client.post("/api/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200
    return response.json()


def bearer(auth):
    return {"Authorization": f"Bearer {auth['token']}"}


def admin_auth(client):
    return login(client, "admin@krikbuzz.local", "AdminPass123!")


def simulate(client, admin, deliveries):
    return client.post(
        "/api/matches/demo/simulate",
        headers=bearer(admin),
        json={"deliveries": deliveries},
    )


def test_public_routes_and_exact_signup_login_contract(client):
    assert client.get("/api/health").json() == {"status": "ok"}
    assert client.get("/health").status_code == 404
    preflight = client.options(
        "/api/auth/login",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == "http://localhost:5173"

    created = signup(client, "  FIRST@example.com ", "First Fan")
    assert set(created) == {"token", "user"}
    assert created["user"] == {
        "id": created["user"]["id"],
        "email": "first@example.com",
        "name": "First Fan",
        "role": "fan",
    }
    assert created["token"]
    assert client.get("/api/auth/me", headers=bearer(created)).json() == created["user"]

    logged_in = login(client, "first@example.com", "test-password")
    assert set(logged_in) == {"token", "user"}
    assert logged_in["user"] == created["user"]
    assert client.post(
        "/api/auth/signup",
        json={"email": "first@example.com", "password": "test-password", "name": "Again"},
    ).status_code == 409


def test_managed_postgres_ssl_urls_are_normalized_for_asyncpg():
    urls = (
        "postgres://user:pass@db.example/krikbuzz?sslmode=require&application_name=live",
        "postgresql://user:pass@db.example/postgres?sslmode=verify-full",
    )
    for url in urls:
        normalized = urlsplit(normalize_database_url(url))
        assert normalized.scheme == "postgresql+asyncpg"
        params = parse_qs(normalized.query)
        assert "sslmode" not in params
        assert params["ssl"][0] in {"require", "verify-full"}
    assert parse_qs(urlsplit(normalize_database_url(urls[0])).query)["application_name"] == ["live"]


def test_seeded_demo_id_balls_since_and_admin_authorization(client):
    matches = client.get("/api/matches").json()
    assert len(matches) == 1
    assert matches[0]["id"] == "demo"

    assert client.post("/api/matches/demo/simulate", json={}).status_code == 401
    fan = login(client)
    assert simulate(client, fan, [{"runs_bat": 1}]).status_code == 403

    admin = admin_auth(client)
    result = simulate(
        client,
        admin,
        [
            {"runs_bat": 0, "extras": 1, "extra_type": "wide"},
            {"runs_bat": 0, "extras": 1, "extra_type": "no_ball"},
            {"runs_bat": 2},
        ],
    )
    assert result.status_code == 200
    balls = client.get("/api/matches/demo/balls?since=0").json()["balls"]
    assert [item["seq"] for item in balls] == [1, 2, 3]
    assert [item["legal"] for item in balls] == [False, False, True]
    assert [item["ball"] for item in balls] == [1, 1, 1]
    assert [item["innings"] for item in balls] == [1, 1, 1]
    required = {
        "type", "seq", "innings", "over", "ball", "runs", "extras",
        "wicket", "legal", "score", "wickets", "run_rate",
    }
    assert required <= balls[0].keys()
    assert balls[0]["type"] == "ball"
    assert isinstance(balls[0]["run_rate"], (int, float))
    assert client.get("/api/matches/demo/balls?since=2").json()["balls"] == [balls[2]]


def test_admin_simulate_accepts_an_empty_request_body(client):
    response = client.post(
        "/api/matches/demo/simulate",
        headers=bearer(admin_auth(client)),
    )
    assert response.status_code == 200
    assert len(response.json()["balls"]) == 1


def test_over_prediction_locking_scoring_and_ranked_leaderboard(client):
    exact = signup(client, "exact@example.com", "Exact")
    adjacent = signup(client, "adjacent@example.com", "Adjacent")
    far = signup(client, "far@example.com", "Far")

    for auth, bucket in ((exact, "6-10"), (adjacent, "0-5"), (far, "11+")):
        assert client.post(
            "/api/matches/demo/predictions",
            headers=bearer(auth),
            json={"innings": 1, "over": 1, "bucket": bucket},
        ).status_code == 201
    duplicate = client.post(
        "/api/matches/demo/predictions",
        headers=bearer(exact),
        json={"innings": 1, "over": 1, "bucket": "0-5"},
    )
    assert duplicate.status_code == 409

    # Five singles and a two produce 7 runs: 6-10 exact, with 0-5 adjacent.
    admin = admin_auth(client)
    with client.websocket_connect("/ws?matchId=demo&since=0") as websocket:
        scored = simulate(
            client,
            admin,
            [{"runs_bat": runs} for runs in (1, 1, 1, 1, 1, 2)],
        )
        assert scored.status_code == 200
        messages = [websocket.receive_json() for _ in range(7)]
    balls = [message for message in messages if message["type"] == "ball"]
    over = next(message for message in messages if message["type"] == "over_scored")
    assert [ball["seq"] for ball in balls] == [1, 2, 3, 4, 5, 6]
    assert over["seq"] == 7
    assert over["innings"] == 1 and over["over"] == 1
    assert over["actual_runs"] == 7
    points = {entry["user_id"]: entry["points"] for entry in over["prediction_points"]}
    assert points == {
        exact["user"]["id"]: 10,
        adjacent["user"]["id"]: 3,
        far["user"]["id"]: 3,
    }
    all_sequences = [message["seq"] for message in messages]
    assert all_sequences == sorted(set(all_sequences))
    locked = client.post(
        "/api/matches/demo/predictions",
        headers=bearer(exact),
        json={"innings": 1, "over": 1, "bucket": "6-10"},
    )
    assert locked.status_code == 409
    leaderboard = client.get("/api/matches/demo/leaderboard").json()
    assert [(row["name"], row["points"], row["rank"]) for row in leaderboard] == [
        ("Exact", 10, 1),
        ("Adjacent", 3, 2),
        ("Far", 3, 3),
    ]


def test_chat_uses_text_moderation_and_five_per_ten_second_limit(client):
    fan = login(client)
    headers = bearer(fan)
    for blocked_text in ("kill yourself", "you are worthless", "i hate women"):
        rejected = client.post(
            "/api/matches/demo/chat", headers=headers, json={"text": blocked_text}
        )
        assert rejected.status_code == 422
    for index in range(5):
        response = client.post(
            "/api/matches/demo/chat",
            headers=headers,
            json={"text": f"Good delivery {index}"},
        )
        assert response.status_code == 201
        assert response.json()["text"] == f"Good delivery {index}"
    limited = client.post(
        "/api/matches/demo/chat", headers=headers, json={"text": "One more"}
    )
    assert limited.status_code == 429


def test_ask_answers_only_stored_statistics_or_refuses(client):
    assert client.post(
        "/api/matches/demo/ask", json={"question": "What is the venue?"}
    ).json() == {
        "answer": "Stored venue: Krikbuzz Arena.",
        "refused": False,
        "match_id": "demo",
    }
    refused = client.post(
        "/api/matches/demo/ask", json={"question": "Who will win next week?"}
    ).json()
    assert refused["refused"] is True
    assert "can't answer" in refused["answer"]


def test_ask_only_reports_batters_bowlers_and_last_over_from_stored_balls(client):
    no_player = client.post(
        "/api/matches/demo/ask", json={"question": "Who is batting now?"}
    ).json()
    assert no_player["refused"] is True

    assert simulate(
        client,
        admin_auth(client),
        [{"runs_bat": 4, "batter": "Stored Batter", "bowler": "Stored Bowler"}],
    ).status_code == 200
    batter = client.post(
        "/api/matches/demo/ask", json={"question": "Who is batting?"}
    ).json()
    bowler = client.post(
        "/api/matches/demo/ask", json={"question": "Who is bowling?"}
    ).json()
    assert batter["answer"] == "Stored batter: Stored Batter."
    assert bowler["answer"] == "Stored bowler: Stored Bowler."
    last_over = client.post(
        "/api/matches/demo/ask", json={"question": "What happened in the last over?"}
    ).json()
    assert "Stored over 1: 4 runs and 0 wickets from 1 legal balls." == last_over["answer"]


def test_configured_llm_question_classifier_receives_stored_stats(client, monkeypatch):
    import json

    calls = []

    async def fake_complete(system, user, max_tokens):
        calls.append(json.loads(user))
        return "score"

    monkeypatch.setattr("backend.app.llm.complete", fake_complete)
    answer = client.post(
        "/api/matches/demo/ask", json={"question": "What is the score?"}
    ).json()
    assert answer["refused"] is False
    assert "Stored score:" in answer["answer"]
    assert calls[0]["stored_stats"]["team_a"] == "Falcons"


def test_configured_llm_moderation_denial_returns_422(client, monkeypatch):
    async def fake_complete(system, user, max_tokens):
        return '{"allowed": false}'

    monkeypatch.setattr("backend.app.llm.complete", fake_complete)
    response = client.post(
        "/api/matches/demo/chat",
        headers=bearer(login(client)),
        json={"text": "Ordinary sports banter"},
    )
    assert response.status_code == 422


def test_ws_replays_balls_in_order_then_delivers_live_ball_messages(client):
    admin = admin_auth(client)
    assert simulate(client, admin, [{"runs_bat": 1}, {"runs_bat": 2}]).status_code == 200
    time.sleep(0.1)
    with client.websocket_connect("/ws?matchId=demo&since=0") as websocket:
        first = websocket.receive_json()
        assert (first["type"], first["seq"]) == ("ball", 1)
        assert {
            "type", "seq", "innings", "over", "ball", "runs", "extras",
            "wicket", "legal", "score", "wickets", "run_rate",
        } <= first.keys()
        result = simulate(client, admin, [{"runs_bat": 3}])
        assert result.status_code == 200
        second = websocket.receive_json()
        queued = []
        while True:
            queued.append(websocket.receive_json())
            if queued[-1]["type"] == "ball":
                break
        third = queued[-1]
        assert (second["type"], second["seq"]) == ("ball", 2)
        assert third["type"] == "ball"
        ball_seqs = [
            row["seq"] for row in client.get("/api/matches/demo/balls?since=0").json()["balls"]
        ]
        assert [first["seq"], second["seq"], third["seq"]] == ball_seqs
        assert third["runs"] == 3


def test_innings_reset_preserves_monotonic_ball_sequence(client):
    admin = admin_auth(client)
    ten_wickets = [{"runs_bat": 0, "wicket": True} for _ in range(10)]
    with client.websocket_connect("/ws?matchId=demo&since=0") as websocket:
        assert simulate(client, admin, ten_wickets).status_code == 200
        messages = [websocket.receive_json() for _ in range(13)]
    balls = [message for message in messages if message["type"] == "ball"]
    summary = next(message for message in messages if message["type"] == "innings_summary")
    start = next(message for message in messages if message["type"] == "innings_start")
    assert len(balls) == 10
    assert summary["innings"] == 1
    assert len(summary["highlights"]) == 3
    assert start["innings"] == 2
    sequences = [message["seq"] for message in messages]
    assert sequences == sorted(set(sequences))
    match = client.get("/api/matches/demo").json()
    assert match["innings"] == 2
    assert match["score"] == 0
    assert match["legal_balls"] == 0
    assert match["innings_scores"] == [
        {
            "innings": 1,
            "score": 0,
            "wickets": 10,
            "legal_balls": 10,
            "overs": "1.4",
            "status": "completed",
        },
        {
            "innings": 2,
            "score": 0,
            "wickets": 0,
            "legal_balls": 0,
            "overs": "0.0",
            "status": "live",
        },
    ]
    assert simulate(client, admin, [{"runs_bat": 1}]).status_code == 200
    balls = client.get("/api/matches/demo/balls?since=0").json()["balls"]
    assert [ball["seq"] for ball in balls] == sorted(ball["seq"] for ball in balls)
    assert balls[9]["innings"] == 1
    assert balls[-1]["innings"] == 2
    assert balls[-1]["seq"] > start["seq"]


def test_summary_always_returns_three_stored_highlights(client):
    assert simulate(
        client, admin_auth(client), [{"runs_bat": 4}, {"runs_bat": 1}]
    ).status_code == 200
    summary = client.get("/api/matches/demo/summary").json()
    assert summary["score"] == 5
    assert len(summary["highlights"]) == 3


def test_demo_simulator_runs_on_its_default_interval(monkeypatch):
    for key in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        monkeypatch.delenv(key, raising=False)
    app = create_app("sqlite+aiosqlite:///:memory:")
    with TestClient(app) as test_client:
        time.sleep(2.2)
        balls = test_client.get("/api/matches/demo/balls").json()["balls"]
        assert balls
        assert balls[0]["seq"] == 1


def test_demo_simulator_can_be_disabled_by_environment(monkeypatch):
    monkeypatch.setenv("DEMO_SIMULATOR_ENABLED", "false")
    app = create_app("sqlite+aiosqlite:///:memory:")
    with TestClient(app) as test_client:
        time.sleep(2.2)
        balls = test_client.get("/api/matches/demo/balls").json()["balls"]
        assert balls == []


def test_commentary_is_broadcast_before_slow_llm_completion(client, monkeypatch):
    async def slow_provider(system, user, max_tokens):
        import asyncio

        await asyncio.sleep(1.5)
        return "A provider-generated line."

    monkeypatch.setattr("backend.app.services.complete", slow_provider)
    admin = admin_auth(client)
    with client.websocket_connect("/ws?matchId=demo&since=0") as websocket:
        started = time.perf_counter()
        response = simulate(client, admin, [{"runs_bat": 4}])
        elapsed = time.perf_counter() - started
        assert response.status_code == 200
        assert elapsed < 1.0
        ball = websocket.receive_json()
        commentary = websocket.receive_json()
        assert ball["type"] == "ball"
        assert commentary["type"] == "commentary"
        assert commentary["text"].startswith("4 run(s)")
