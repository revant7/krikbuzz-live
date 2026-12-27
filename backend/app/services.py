import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .llm import complete
from .models import Ball, ChatMessage, InningsRecord, Match, MatchEvent, Prediction, User

logger = logging.getLogger(__name__)
BALLS_PER_INNINGS = 120


def ball_data(ball: Ball) -> dict[str, Any]:
    return {
        "type": "ball",
        "seq": ball.seq,
        "innings": ball.innings,
        "over": ball.over_number,
        "ball": ball.ball_in_over,
        "runs": ball.runs_bat + ball.extras,
        "runs_bat": ball.runs_bat,
        "extras": ball.extras,
        "extra_type": ball.extra_type,
        "batter": ball.batter,
        "bowler": ball.bowler,
        "wicket": ball.wicket,
        "legal": ball.legal,
        "score": ball.score_after,
        "wickets": ball.wickets_after,
        "legal_balls": ball.legal_balls_after,
        "run_rate": ball.run_rate,
    }


def event_data(event: MatchEvent) -> dict[str, Any]:
    return {"type": event.event_type, "seq": event.seq, **event.payload}


async def append_event(
    session: AsyncSession, match: Match, event_type: str, payload: dict[str, Any]
) -> MatchEvent:
    seq = match.next_seq
    match.next_seq += 1
    event = MatchEvent(match_id=match.id, seq=seq, event_type=event_type, payload=payload)
    session.add(event)
    await session.flush()
    return event


def bucket_for_runs(runs: int) -> str:
    if runs <= 5:
        return "0-5"
    if runs <= 10:
        return "6-10"
    return "11+"


def make_innings_highlights(
    number: int, score: int, wickets: int, legal_balls: int, balls: list[Ball]
) -> list[str]:
    over_runs: dict[int, int] = {}
    for ball in balls:
        over_runs[ball.over_number] = over_runs.get(ball.over_number, 0) + ball.runs_bat + ball.extras
    best_over = max(over_runs.items(), key=lambda item: (item[1], -item[0])) if over_runs else None
    boundaries = sum(ball.runs_bat in (4, 6) for ball in balls)
    return [
        f"Innings {number}: {score}/{wickets} after {legal_balls // 6}.{legal_balls % 6} overs.",
        f"{legal_balls // 6}.{legal_balls % 6} overs were bowled with {boundaries} batter boundaries.",
        (
            f"Over {best_over[0]} was the highest-scoring over with {best_over[1]} runs."
            if best_over
            else "No deliveries were recorded in this innings."
        ),
    ]


async def record_ball(
    session: AsyncSession, match_id: str, delivery
) -> tuple[Match, Ball, dict[str, Any], list[dict[str, Any]]]:
    match = await session.scalar(
        select(Match)
        .where(Match.id == match_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if match is None:
        raise HTTPException(status_code=404, detail="Match not found")
    innings_record = await session.scalar(
        select(InningsRecord)
        .where(
            InningsRecord.match_id == match_id,
            InningsRecord.number == match.current_innings,
        )
        .with_for_update()
    )
    if innings_record is None:
        innings_record = InningsRecord(match_id=match_id, number=match.current_innings)
        session.add(innings_record)

    legal = delivery.extra_type not in {"wide", "no_ball"}
    ball = Ball(
        match_id=match.id,
        seq=match.next_seq,
        innings=match.current_innings,
        over_number=match.legal_balls // 6 + 1,
        ball_in_over=match.legal_balls % 6 + 1,
        runs_bat=delivery.runs_bat,
        extras=delivery.extras,
        extra_type=delivery.extra_type,
        batter=getattr(delivery, "batter", None),
        bowler=getattr(delivery, "bowler", None),
        wicket=delivery.wicket,
        legal=legal,
    )
    match.next_seq += 1
    match.last_ball_seq = ball.seq
    match.status = "live"
    match.score += delivery.runs_bat + delivery.extras
    match.wickets += int(delivery.wicket)
    if legal:
        match.legal_balls += 1
    innings_record.score = match.score
    innings_record.wickets = match.wickets
    innings_record.legal_balls = match.legal_balls
    run_rate = (
        round(match.score / (match.legal_balls / 6), 2) if match.legal_balls else 0.0
    )
    session.add(ball)
    ball.score_after = match.score
    ball.wickets_after = match.wickets
    ball.legal_balls_after = match.legal_balls
    ball.run_rate = run_rate
    await session.flush()

    live_data = {
        "type": "ball",
        "seq": ball.seq,
        "innings": ball.innings,
        "over": ball.over_number,
        "ball": ball.ball_in_over,
        "runs": ball.runs_bat + ball.extras,
        "runs_bat": ball.runs_bat,
        "extras": ball.extras,
        "extra_type": ball.extra_type,
        "batter": ball.batter,
        "bowler": ball.bowler,
        "wicket": ball.wicket,
        "legal": ball.legal,
        "score": match.score,
        "wickets": match.wickets,
        "legal_balls": match.legal_balls,
        "run_rate": run_rate,
    }

    side_events: list[dict[str, Any]] = []
    over_completed = legal and match.legal_balls % 6 == 0
    if over_completed:
        over_runs = await session.scalar(
            select(func.coalesce(func.sum(Ball.runs_bat + Ball.extras), 0)).where(
                Ball.match_id == match.id,
                Ball.innings == ball.innings,
                Ball.over_number == ball.over_number,
            )
        )
        actual_bucket = bucket_for_runs(over_runs or 0)
        bucket_order = {"0-5": 0, "6-10": 1, "11+": 2}
        predictions = await session.scalars(
            select(Prediction).where(
                Prediction.match_id == match.id,
                Prediction.innings == ball.innings,
                Prediction.over_number == ball.over_number,
                Prediction.scored.is_(False),
            )
        )
        prediction_points = []
        for prediction in predictions:
            distance = abs(bucket_order[prediction.bucket] - bucket_order[actual_bucket])
            prediction.points = 10 if distance == 0 else 3 if distance == 1 else 0
            prediction.scored = True
            prediction_points.append(
                {
                    "user_id": prediction.user_id,
                    "points": prediction.points,
                    "predicted_bucket": prediction.bucket,
                }
            )
        scored_event = await append_event(
            session,
            match,
            "over_scored",
            {
                "innings": ball.innings,
                "over": ball.over_number,
                "actual_runs": over_runs or 0,
                "bucket": actual_bucket,
                "prediction_points": prediction_points,
            },
        )
        side_events.append(event_data(scored_event))

    should_start_next_innings = match.legal_balls >= BALLS_PER_INNINGS or match.wickets >= 10
    if should_start_next_innings:
        innings_record.status = "completed"
        finished_balls = list(
            (
                await session.scalars(
                    select(Ball)
                    .where(
                        Ball.match_id == match_id,
                        Ball.innings == match.current_innings,
                    )
                    .order_by(Ball.seq)
                )
            ).all()
        )
        innings_record.highlights = make_innings_highlights(
            match.current_innings,
            match.score,
            match.wickets,
            match.legal_balls,
            finished_balls,
        )
        summary_event = await append_event(
            session,
            match,
            "innings_summary",
            {
                "innings": match.current_innings,
                "score": match.score,
                "wickets": match.wickets,
                "legal_balls": match.legal_balls,
                "overs": f"{match.legal_balls // 6}.{match.legal_balls % 6}",
                "highlights": innings_record.highlights,
            },
        )
        side_events.append(event_data(summary_event))
        match.current_innings += 1
        match.score = 0
        match.wickets = 0
        match.legal_balls = 0
        session.add(InningsRecord(match_id=match_id, number=match.current_innings))
        innings_start = await append_event(
            session,
            match,
            "innings_start",
            {"innings": match.current_innings, "score": 0, "wickets": 0},
        )
        side_events.append(event_data(innings_start))
    await session.commit()
    return match, ball, live_data, side_events


async def record_chat(
    session: AsyncSession, match_id: str, user: User, message: str
) -> tuple[ChatMessage, MatchEvent]:
    match = await session.scalar(
        select(Match)
        .where(Match.id == match_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if match is None:
        raise HTTPException(status_code=404, detail="Match not found")

    cutoff = datetime.now(timezone.utc) - timedelta(seconds=10)
    recent = await session.scalar(
        select(func.count(ChatMessage.id)).where(
            ChatMessage.match_id == match_id,
            ChatMessage.user_id == user.id,
            ChatMessage.created_at >= cutoff,
        )
    )
    if recent >= 5:
        raise HTTPException(status_code=429, detail="Chat rate limit exceeded")
    normalized = " ".join(message.split())
    lowered = normalized.casefold()
    blocked_terms = ("kill yourself", "go die", "i hope you die", "i'll kill you", "i will kill you")
    if any(term in lowered for term in blocked_terms):
        raise HTTPException(status_code=422, detail="Message rejected by moderation")

    event = await append_event(
        session,
        match,
        "chat",
        {"user_id": user.id, "name": user.display_name, "text": normalized},
    )
    chat = ChatMessage(
        match_id=match_id,
        user_id=user.id,
        display_name=user.display_name,
        message=normalized,
        seq=event.seq,
    )
    session.add(chat)
    await session.commit()
    return chat, event


async def generate_commentary(maker, hub, redis_bridge, match_id: str, payload: dict, lock) -> None:
    if payload["wicket"]:
        text = f"Wicket! Score {payload['score']}/{payload['wickets']}."
    elif payload["runs"] == 0:
        text = f"Dot ball. Score {payload['score']}/{payload['wickets']}."
    else:
        text = f"{payload['runs']} run(s). Score {payload['score']}/{payload['wickets']}."
    try:
        await persist_commentary(
            maker, hub, redis_bridge, match_id, text, lock, "commentary", payload["seq"]
        )
        model_text = await complete(
            "You are a cricket commentator. Write one concise, neutral sentence about only "
            "the supplied delivery and score. Do not invent players, events, or context.",
            json.dumps(
                {
                    "innings": payload["innings"],
                    "over": payload["over"],
                    "ball": payload["ball"],
                    "runs": payload["runs"],
                    "wicket": payload["wicket"],
                    "score": payload["score"],
                    "wickets": payload["wickets"],
                    "run_rate": payload["run_rate"],
                }
            ),
            max_tokens=48,
        )
        if model_text and model_text != text:
            await persist_commentary(
                maker,
                hub,
                redis_bridge,
                match_id,
                model_text[:300],
                lock,
                "commentary",
                payload["seq"],
            )
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Unable to persist commentary for match %s", match_id)


async def generate_innings_summary(maker, hub, redis_bridge, match_id: str, payload: dict, lock) -> None:
    candidates = payload.get("highlights")
    if not isinstance(candidates, list) or len(candidates) != 3:
        return
    try:
        response = await complete(
            "Select all three factual highlights from the supplied list and return them "
            "as a JSON array of exactly three strings. Copy each string exactly; do not "
            "rewrite, add, omit, or invent any fact.",
            json.dumps({"highlights": candidates}, ensure_ascii=False),
            max_tokens=120,
        )
        if not response:
            return
        selected = json.loads(response)
        if (
            not isinstance(selected, list)
            or len(selected) != 3
            or len(set(selected)) != 3
            or any(item not in candidates for item in selected)
        ):
            logger.warning("LLM returned non-extractive innings highlights for match %s", match_id)
            return
        if selected == candidates:
            return
        async with lock:
            async with maker() as session:
                match = await session.scalar(
                    select(Match)
                    .where(Match.id == match_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if match is None:
                    return
                inning = await session.scalar(
                    select(InningsRecord).where(
                        InningsRecord.match_id == match_id,
                        InningsRecord.number == payload["innings"],
                    )
                )
                if inning is not None:
                    inning.highlights = selected
                event = await append_event(
                    session,
                    match,
                    "innings_summary",
                    {**payload, "highlights": selected},
                )
                await session.commit()
                data = event_data(event)
            hub.dispatch(match_id, data)
            if redis_bridge:
                await redis_bridge.publish(match_id, data)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Unable to generate innings highlights for match %s", match_id)


async def persist_commentary(
    maker, hub, redis_bridge, match_id, text, lock, event_type, ball_seq: int
) -> None:
    async with lock:
        async with maker() as session:
            match = await session.scalar(
                select(Match)
                .where(Match.id == match_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if match is None:
                return
            event = await append_event(
                session, match, event_type, {"text": text, "ball_seq": ball_seq}
            )
            await session.commit()
            data = event_data(event)
        hub.dispatch(match_id, data)
        if redis_bridge:
            await redis_bridge.publish(match_id, data)
