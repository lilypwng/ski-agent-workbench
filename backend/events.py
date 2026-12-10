from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any


class EventBroker:
    """In-process SSE pub/sub broker for realtime multi-agent workbench sync."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[str]] = set()

    @property
    def online_count(self) -> int:
        return len(self._subscribers)

    def subscribe(self) -> asyncio.Queue[str]:
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[str]) -> None:
        self._subscribers.discard(q)

    async def broadcast(self, entity: str, action: str, item_id: str = "") -> None:
        payload: dict[str, Any] = {
            "type": "sync",
            "entity": entity,
            "action": action,
            "id": item_id,
            "ts": datetime.now(timezone.utc).isoformat(),
            "onlineCount": self.online_count,
        }
        message = f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
        dead: list[asyncio.Queue[str]] = []
        for q in list(self._subscribers):
            try:
                q.put_nowait(message)
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)


broker = EventBroker()
