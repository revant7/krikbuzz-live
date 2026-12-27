import asyncio
import random
from types import SimpleNamespace

from sqlalchemy import select

from .models import Match
from .services import generate_commentary, generate_innings_summary, record_ball


async def run_demo_simulator(
    maker, hub, redis_bridge, interval: float = 2.0, background_tasks=None
) -> None:
    """Keep the seeded demo fixture moving, resetting innings while retaining seq."""
    interval = min(3.0, max(0.1, interval))
    choices = (
        SimpleNamespace(runs_bat=0, extras=0, extra_type=None, wicket=False),
        SimpleNamespace(runs_bat=1, extras=0, extra_type=None, wicket=False),
        SimpleNamespace(runs_bat=2, extras=0, extra_type=None, wicket=False),
        SimpleNamespace(runs_bat=4, extras=0, extra_type=None, wicket=False),
        SimpleNamespace(runs_bat=0, extras=1, extra_type="wide", wicket=False),
        SimpleNamespace(runs_bat=0, extras=1, extra_type="no_ball", wicket=False),
        SimpleNamespace(runs_bat=0, extras=0, extra_type=None, wicket=True),
    )
    while True:
        await asyncio.sleep(interval)
        lock = hub.lock_for("demo")
        async with lock:
            async with maker() as session:
                match_exists = await session.scalar(
                    select(Match.id).where(Match.id == "demo")
                )
                if match_exists is None:
                    continue
                match, ball, data, side_events = await record_ball(
                    session, "demo", random.choice(choices)
                )
                commentary_payload = dict(data)
            hub.dispatch("demo", data)
            if redis_bridge:
                await redis_bridge.publish("demo", data)
            for side_event in side_events:
                hub.dispatch("demo", side_event)
                if redis_bridge:
                    await redis_bridge.publish("demo", side_event)
        commentary_task = asyncio.create_task(
            generate_commentary(maker, hub, redis_bridge, "demo", commentary_payload, lock)
        )
        summary_tasks = [
            asyncio.create_task(
                generate_innings_summary(maker, hub, redis_bridge, "demo", event, lock)
            )
            for event in side_events
            if event.get("type") == "innings_summary"
        ]
        if background_tasks is not None:
            background_tasks.add(commentary_task)
            commentary_task.add_done_callback(background_tasks.discard)
            for task in summary_tasks:
                background_tasks.add(task)
                task.add_done_callback(background_tasks.discard)
