import asyncio
import json
import logging
import uuid
from collections import defaultdict
from typing import Any

logger = logging.getLogger(__name__)


class LocalHub:
    def __init__(self) -> None:
        self._queues: dict[str, set[asyncio.Queue]] = defaultdict(set)
        self._locks: dict[str, asyncio.Lock] = {}

    def lock_for(self, match_id: str) -> asyncio.Lock:
        if match_id not in self._locks:
            self._locks[match_id] = asyncio.Lock()
        return self._locks[match_id]

    def subscribe(self, match_id: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue()
        self._queues[match_id].add(queue)
        return queue

    def unsubscribe(self, match_id: str, queue: asyncio.Queue) -> None:
        self._queues[match_id].discard(queue)
        if not self._queues[match_id]:
            self._queues.pop(match_id, None)

    def dispatch(self, match_id: str, event: dict[str, Any]) -> None:
        for queue in tuple(self._queues.get(match_id, ())):
            queue.put_nowait(event)


class RedisBridge:
    """Optional cross-process fan-out; the in-process hub remains authoritative locally."""

    def __init__(self, url: str, hub: LocalHub) -> None:
        self.url = url
        self.hub = hub
        self.instance_id = uuid.uuid4().hex
        self.client = None
        self._listener: asyncio.Task | None = None

    async def start(self) -> None:
        try:
            from redis.asyncio import Redis

            self.client = Redis.from_url(self.url, decode_responses=True)
            await self.client.ping()
            self._listener = asyncio.create_task(self._listen())
        except Exception:
            logger.exception("Redis unavailable; using the local WebSocket hub")
            self.client = None

    async def publish(self, match_id: str, event: dict[str, Any]) -> None:
        if self.client is not None:
            try:
                payload = {**event, "_origin": self.instance_id}
                await self.client.publish(f"match:{match_id}", json.dumps(payload))
            except Exception:
                logger.exception("Redis publish failed; local delivery is unaffected")

    async def _listen(self) -> None:
        pubsub = self.client.pubsub()
        await pubsub.psubscribe("match:*")
        try:
            async for item in pubsub.listen():
                if item.get("type") != "pmessage":
                    continue
                match_id = item["channel"].rsplit(":", 1)[1]
                event = json.loads(item["data"])
                if event.pop("_origin", None) == self.instance_id:
                    continue
                self.hub.dispatch(match_id, event)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Redis subscription stopped")
        finally:
            await pubsub.aclose()

    async def close(self) -> None:
        if self._listener:
            self._listener.cancel()
            try:
                await self._listener
            except asyncio.CancelledError:
                pass
        if self.client:
            await self.client.aclose()
