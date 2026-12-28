import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .db import create_engine_and_sessionmaker, get_session
from .llm import grounded_intent, moderate_text
from .models import Ball, Base, ChatMessage, InningsRecord, Match, Prediction, User
from .realtime import LocalHub, RedisBridge
from .schemas import AskInput, BallInput, ChatInput, LoginInput, PredictionInput, SignupInput, SimulateInput
from .security import create_access_token, decode_access_token, hash_password, verify_password
from .services import (
    ball_data,
    event_data,
    generate_commentary,
    generate_innings_summary,
    make_innings_highlights,
    record_ball,
    record_chat,
)
from .simulator import run_demo_simulator

logger = logging.getLogger(__name__)
bearer = HTTPBearer(auto_error=False)


def user_data(user: User) -> dict:
    return {"id": user.id, "email": user.email, "name": user.display_name, "role": user.role}


def innings_data(row: InningsRecord) -> dict:
    return {
        "innings": row.number,
        "score": row.score,
        "wickets": row.wickets,
        "legal_balls": row.legal_balls,
        "overs": f"{row.legal_balls // 6}.{row.legal_balls % 6}",
        "status": row.status,
    }


async def match_data(match: Match, session: AsyncSession) -> dict:
    innings = (
        await session.scalars(
            select(InningsRecord)
            .where(InningsRecord.match_id == match.id)
            .order_by(InningsRecord.number)
        )
    ).all()
    return {
        "id": match.id,
        "title": match.title,
        "team_a": match.team_a,
        "team_b": match.team_b,
        "venue": match.venue,
        "status": match.status,
        "innings": match.current_innings,
        "score": match.score,
        "wickets": match.wickets,
        "legal_balls": match.legal_balls,
        "overs": f"{match.legal_balls // 6}.{match.legal_balls % 6}",
        "last_seq": match.last_ball_seq,
        "innings_scores": [innings_data(row) for row in innings],
    }


async def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: AsyncSession = Depends(get_session),
) -> User:
    if credentials is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    claims = decode_access_token(credentials.credentials)
    subject = claims.get("sub") if claims else None
    if not isinstance(subject, str) or not subject.isdigit():
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    user = await session.get(User, int(subject))
    if user is None:
        raise HTTPException(status_code=401, detail="User no longer exists")
    return user


async def admin_user(user: User = Depends(current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator role required")
    return user


async def seed_demo(maker) -> None:
    async with maker() as session:
        admin = await session.scalar(select(User).where(User.email == settings.admin_email))
        if admin is None:
            session.add_all(
                [User(
                    email=settings.admin_email,
                    display_name="Demo Admin",
                    password_hash=hash_password(settings.admin_password),
                    role="admin",
                )]
            )
        demo_fan = await session.scalar(select(User).where(User.email == "fan@krikbuzz.local"))
        if demo_fan is None:
            session.add(
                User(
                    email="fan@krikbuzz.local",
                    display_name="Demo Fan",
                    password_hash=hash_password("FanPass123!"),
                    role="fan",
                )
            )
        demo_match = await session.get(Match, "demo")
        if demo_match is None:
            session.add(
                Match(
                    id="demo",
                    title="Krikbuzz Demo T20",
                    team_a="Falcons",
                    team_b="Titans",
                    venue="Krikbuzz Arena",
                    status="live",
                    current_innings=1,
                )
            )
        if await session.scalar(
            select(InningsRecord.id).where(
                InningsRecord.match_id == "demo", InningsRecord.number == 1
            )
        ) is None:
            session.add(InningsRecord(match_id="demo", number=1))
        await session.commit()


def create_app(
    database_url: str | None = None, simulator_enabled: bool | None = None
) -> FastAPI:
    engine, maker = create_engine_and_sessionmaker(database_url or settings.database_url)
    use_simulator = (
        settings.demo_simulator_enabled if simulator_enabled is None else simulator_enabled
    )
    hub = LocalHub()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        await seed_demo(maker)
        redis_bridge = RedisBridge(settings.redis_url, hub) if settings.redis_url else None
        if redis_bridge:
            await redis_bridge.start()
        app.state.redis_bridge = redis_bridge
        simulator = (
            asyncio.create_task(
                run_demo_simulator(
                    maker,
                    hub,
                    redis_bridge,
                    interval=2.0,
                    background_tasks=app.state.background_tasks,
                )
            )
            if use_simulator
            else None
        )
        try:
            yield
        finally:
            if simulator:
                simulator.cancel()
                try:
                    await simulator
                except asyncio.CancelledError:
                    pass
            background = tuple(app.state.background_tasks)
            for task in background:
                task.cancel()
            if background:
                await asyncio.gather(*background, return_exceptions=True)
            if redis_bridge:
                await redis_bridge.close()
            await engine.dispose()

    app = FastAPI(
        title="Krikbuzz Live API",
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
        swagger_ui_oauth2_redirect_url="/api/docs/oauth2-redirect",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )
    app.state.sessionmaker = maker
    app.state.hub = hub
    app.state.engine = engine
    app.state.background_tasks = set()

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    @app.post("/api/auth/signup", status_code=201)
    async def signup(data: SignupInput, session: AsyncSession = Depends(get_session)):
        email = data.email.strip().lower()
        name = data.name.strip()
        if not name:
            raise HTTPException(status_code=422, detail="Name is required")
        if await session.scalar(select(User.id).where(User.email == email)):
            raise HTTPException(status_code=409, detail="Email already registered")
        user = User(
            email=email,
            display_name=name,
            password_hash=hash_password(data.password),
            role="fan",
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return {"token": create_access_token(user.id, user.role), "user": user_data(user)}

    @app.post("/api/auth/login")
    async def login(data: LoginInput, session: AsyncSession = Depends(get_session)):
        user = await session.scalar(select(User).where(User.email == data.email.strip().lower()))
        if user is None or not verify_password(data.password, user.password_hash):
            raise HTTPException(status_code=401, detail="Incorrect email or password")
        return {"token": create_access_token(user.id, user.role), "user": user_data(user)}

    @app.get("/api/auth/me")
    async def me(user: User = Depends(current_user)):
        return user_data(user)

    @app.get("/api/matches")
    async def list_matches(session: AsyncSession = Depends(get_session)):
        matches = await session.scalars(select(Match).order_by(Match.id))
        return [await match_data(match, session) for match in matches]

    @app.get("/api/matches/{match_id}")
    async def get_match(match_id: str, session: AsyncSession = Depends(get_session)):
        match = await session.get(Match, match_id)
        if match is None:
            raise HTTPException(status_code=404, detail="Match not found")
        return await match_data(match, session)

    @app.get("/api/matches/{match_id}/balls")
    async def get_balls(
        match_id: str,
        since: int = Query(default=0, ge=0),
        session: AsyncSession = Depends(get_session),
    ):
        if await session.get(Match, match_id) is None:
            raise HTTPException(status_code=404, detail="Match not found")
        balls = await session.scalars(
            select(Ball)
            .where(Ball.match_id == match_id, Ball.seq > since)
            .order_by(Ball.seq)
        )
        return {"balls": [ball_data(ball) for ball in balls]}

    @app.get("/api/matches/{match_id}/summary")
    async def innings_summary(match_id: str, session: AsyncSession = Depends(get_session)):
        match = await session.get(Match, match_id)
        if match is None:
            raise HTTPException(status_code=404, detail="Match not found")
        innings_rows = list(
            (
                await session.scalars(
                    select(InningsRecord)
                    .where(InningsRecord.match_id == match_id)
                    .order_by(InningsRecord.number)
                )
            ).all()
        )
        current = next(
            (row for row in innings_rows if row.number == match.current_innings),
            innings_rows[-1] if innings_rows else None,
        )
        number = current.number if current else match.current_innings
        runs = current.score if current else 0
        wickets = current.wickets if current else 0
        legal_balls = current.legal_balls if current else 0
        latest_balls = list(
            (
                await session.scalars(
                    select(Ball)
                    .where(Ball.match_id == match_id, Ball.innings == number)
                    .order_by(Ball.seq)
                )
            ).all()
        )
        highlights = (
            current.highlights
            if current and current.highlights
            else make_innings_highlights(number, runs, wickets, legal_balls, latest_balls)
        )
        return {
            "match_id": match_id,
            "innings": number,
            "score": runs,
            "wickets": wickets,
            "overs": f"{legal_balls // 6}.{legal_balls % 6}",
            "highlights": highlights,
            "innings_scores": [innings_data(row) for row in innings_rows],
        }

    @app.post("/api/matches/{match_id}/predictions", status_code=201)
    async def submit_prediction(
        match_id: str,
        data: PredictionInput,
        request: Request,
        user: User = Depends(current_user),
        session: AsyncSession = Depends(get_session),
    ):
        lock = request.app.state.hub.lock_for(match_id)
        async with lock:
            match = await session.scalar(
                select(Match)
                .where(Match.id == match_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if match is None:
                raise HTTPException(status_code=404, detail="Match not found")
            started = await session.scalar(
                select(Ball.id)
                .where(
                    Ball.match_id == match_id,
                    Ball.innings == data.innings,
                    Ball.over_number == data.over,
                )
                .limit(1)
            )
            if started is not None:
                raise HTTPException(status_code=409, detail="Predictions lock once the over starts")
            existing = await session.scalar(
                select(Prediction.id).where(
                    Prediction.match_id == match_id,
                    Prediction.user_id == user.id,
                    Prediction.innings == data.innings,
                    Prediction.over_number == data.over,
                )
            )
            if existing is not None:
                raise HTTPException(status_code=409, detail="Prediction already submitted")
            prediction = Prediction(
                match_id=match_id,
                user_id=user.id,
                innings=data.innings,
                over_number=data.over,
                bucket=data.bucket,
            )
            session.add(prediction)
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise HTTPException(status_code=409, detail="Prediction already submitted") from exc
        return {
            "id": prediction.id,
            "match_id": match_id,
            "innings": prediction.innings,
            "over": prediction.over_number,
            "bucket": prediction.bucket,
        }

    @app.get("/api/matches/{match_id}/leaderboard")
    async def leaderboard(match_id: str, session: AsyncSession = Depends(get_session)):
        if await session.get(Match, match_id) is None:
            raise HTTPException(status_code=404, detail="Match not found")
        rows = (
            await session.execute(
                select(
                    User.id,
                    User.display_name,
                    func.sum(Prediction.points).label("points"),
                )
                .join(Prediction, Prediction.user_id == User.id)
                .where(Prediction.match_id == match_id)
                .group_by(User.id, User.display_name)
                .order_by(func.sum(Prediction.points).desc(), User.display_name, User.id)
            )
        ).all()
        return [
            {"rank": rank, "user_id": user_id, "name": name, "points": points or 0}
            for rank, (user_id, name, points) in enumerate(rows, 1)
        ]

    @app.post("/api/matches/{match_id}/chat", status_code=201)
    async def send_chat(
        match_id: str,
        data: ChatInput,
        request: Request,
        user: User = Depends(current_user),
        session: AsyncSession = Depends(get_session),
    ):
        if not await moderate_text(data.text):
            raise HTTPException(status_code=422, detail="Message rejected by moderation")
        async with request.app.state.hub.lock_for(match_id):
            chat, event = await record_chat(session, match_id, user, data.text)
            await publish(request, match_id, event)
        return {
            "id": chat.id,
            "seq": chat.seq,
            "user_id": user.id,
            "name": chat.display_name,
            "text": chat.message,
        }

    @app.post("/api/matches/{match_id}/ask")
    async def ask_match(match_id: str, data: AskInput, session: AsyncSession = Depends(get_session)):
        match = await session.get(Match, match_id)
        if match is None:
            raise HTTPException(status_code=404, detail="Match not found")
        question = data.question.casefold()
        if "last over" in question or "previous over" in question:
            intent = "last_over"
        elif "batter" in question or "batting" in question:
            intent = "batter"
        elif "bowler" in question or "bowling" in question:
            intent = "bowler"
        elif any(term in question for term in ("score", "runs", "wicket", "overs", "over")):
            intent = "score"
        elif "venue" in question or "where" in question:
            intent = "venue"
        elif "team" in question or "playing" in question:
            intent = "teams"
        elif "status" in question or "innings" in question:
            intent = "status"
        else:
            intent = "refusal"
        if intent == "refusal":
            return {
                "answer": "I can't answer that from the stored match statistics.",
                "refused": True,
                "match_id": match.id,
            }
        latest_ball = await session.scalar(
            select(Ball)
            .where(Ball.match_id == match_id, Ball.innings == match.current_innings)
            .order_by(Ball.seq.desc())
            .limit(1)
        )
        facts = {
            "team_a": match.team_a,
            "team_b": match.team_b,
            "venue": match.venue,
            "status": match.status,
            "innings": match.current_innings,
            "score": match.score,
            "wickets": match.wickets,
            "legal_balls": match.legal_balls,
            "overs": f"{match.legal_balls // 6}.{match.legal_balls % 6}",
            "latest_batter": latest_ball.batter if latest_ball else None,
            "latest_bowler": latest_ball.bowler if latest_ball else None,
        }
        selected = intent
        classified = await grounded_intent(
            data.question,
            facts,
            ("score", "venue", "teams", "status", "last_over", "batter", "bowler", "refusal"),
        )
        if classified == "refusal":
            selected = "refusal"
        if selected == "refusal":
            return {
                "answer": "I can't answer that from the stored match statistics.",
                "refused": True,
                "match_id": match.id,
            }
        if selected == "venue":
            answer = f"Stored venue: {facts['venue']}."
        elif selected == "teams":
            answer = f"Stored teams: {facts['team_a']} and {facts['team_b']}."
        elif selected in {"batter", "bowler"}:
            player = facts["latest_batter" if selected == "batter" else "latest_bowler"]
            if not player:
                return {
                    "answer": f"I can't answer that from the stored {selected} data.",
                    "refused": True,
                    "match_id": match.id,
                }
            answer = f"Stored {selected}: {player}."
        elif selected == "last_over":
            balls = list(
                (
                    await session.scalars(
                        select(Ball)
                        .where(Ball.match_id == match_id, Ball.innings == match.current_innings)
                        .order_by(Ball.seq)
                    )
                ).all()
            )
            if not balls:
                return {
                    "answer": "I can't answer that because no deliveries are stored for this innings.",
                    "refused": True,
                    "match_id": match.id,
                }
            over_number = balls[-1].over_number
            over_balls = [ball for ball in balls if ball.over_number == over_number]
            runs = sum(ball.runs_bat + ball.extras for ball in over_balls)
            wickets = sum(ball.wicket for ball in over_balls)
            answer = (
                f"Stored over {over_number}: {runs} runs and {wickets} wickets "
                f"from {sum(ball.legal for ball in over_balls)} legal balls."
            )
        elif selected == "status":
            answer = (
                f"Stored match status: {facts['status']}; "
                f"current innings: {facts['innings']}."
            )
        else:
            answer = (
                f"Stored score: {facts['score']}/{facts['wickets']} in innings {facts['innings']}, "
                f"after {facts['overs']} overs."
            )
        return {"answer": answer, "refused": False, "match_id": match.id}

    @app.post("/api/matches/{match_id}/simulate")
    async def simulate(
        match_id: str,
        request: Request,
        data: SimulateInput | None = None,
        _: User = Depends(admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        lock = request.app.state.hub.lock_for(match_id)
        deliveries = data.deliveries if data and data.deliveries else [random_delivery()]
        published: list[dict] = []
        async with lock:
            if await session.get(Match, match_id) is None:
                raise HTTPException(status_code=404, detail="Match not found")
            for delivery in deliveries:
                match, ball, live_data, side_events = await record_ball(session, match_id, delivery)
                await publish(request, match_id, live_data)
                for side_event in side_events:
                    await publish(request, match_id, side_event)
                    if side_event["type"] == "innings_summary":
                        schedule_innings_summary(request, match_id, side_event, lock)
                schedule_commentary(request, match_id, dict(live_data), lock)
                published.append(live_data)
        await session.refresh(match)
        return {"match": await match_data(match, session), "balls": published}

    @app.get("/api/matches/{match_id}/chat")
    async def get_chat(
        match_id: str,
        limit: int = Query(default=50, ge=1, le=200),
        session: AsyncSession = Depends(get_session),
    ):
        if await session.get(Match, match_id) is None:
            raise HTTPException(status_code=404, detail="Match not found")
        rows = await session.scalars(
            select(ChatMessage)
            .where(ChatMessage.match_id == match_id)
            .order_by(ChatMessage.seq.desc())
            .limit(limit)
        )
        return [
            {
                "seq": row.seq,
                "user_id": row.user_id,
                "name": row.display_name,
                "text": row.message,
            }
            for row in reversed(list(rows))
        ]

    @app.websocket("/ws")
    async def match_socket(
        websocket: WebSocket,
        matchId: str = Query(...),
        since: int = Query(default=0, ge=0),
    ):
        await websocket.accept()
        queue = hub.subscribe(matchId)
        try:
            async with maker() as session:
                if await session.get(Match, matchId) is None:
                    await websocket.close(code=4404)
                    return
                replay = await session.scalars(
                    select(Ball)
                    .where(Ball.match_id == matchId, Ball.seq > since)
                    .order_by(Ball.seq)
                )
                cursor = since
                for ball in replay:
                    live_data = ball_data(ball)
                    await websocket.send_json(live_data)
                    cursor = max(cursor, ball.seq)
            while True:
                live_data = await queue.get()
                if live_data.get("type") == "ball":
                    if live_data["seq"] <= cursor:
                        continue
                    cursor = live_data["seq"]
                await websocket.send_json(live_data)
        except WebSocketDisconnect:
            pass
        finally:
            hub.unsubscribe(matchId, queue)

    return app


def random_delivery() -> BallInput:
    from random import choice

    return choice(
        [
            BallInput(runs_bat=0),
            BallInput(runs_bat=1),
            BallInput(runs_bat=2),
            BallInput(runs_bat=4),
            BallInput(extras=1, extra_type="wide"),
            BallInput(wicket=True),
        ]
    )


async def publish(request: Request, match_id: str, event: dict) -> None:
    request.app.state.hub.dispatch(match_id, event)
    bridge = request.app.state.redis_bridge
    if bridge:
        await bridge.publish(match_id, event)


def schedule_commentary(request: Request, match_id: str, payload: dict, lock) -> None:
    task = asyncio.create_task(
        generate_commentary(
            request.app.state.sessionmaker,
            request.app.state.hub,
            request.app.state.redis_bridge,
            match_id,
            payload,
            lock,
        )
    )
    tasks = request.app.state.background_tasks
    tasks.add(task)

    def finish(completed_task):
        tasks.discard(completed_task)
        if completed_task.cancelled():
            return
        error = completed_task.exception()
        if error:
            logger.error("Background commentary failed: %s", error)

    task.add_done_callback(finish)


def schedule_innings_summary(request: Request, match_id: str, payload: dict, lock) -> None:
    task = asyncio.create_task(
        generate_innings_summary(
            request.app.state.sessionmaker,
            request.app.state.hub,
            request.app.state.redis_bridge,
            match_id,
            payload,
            lock,
        )
    )
    tasks = request.app.state.background_tasks
    tasks.add(task)
    task.add_done_callback(tasks.discard)


app = create_app()
