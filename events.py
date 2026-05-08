"""Lightweight in-process event bus shared between the bot and the web server."""

from collections import defaultdict
from typing import Any, Callable


class EventBus:
    def __init__(self) -> None:
        self._handlers: dict[str, list[Callable]] = defaultdict(list)

    def on(self, event: str, fn: Callable) -> None:
        self._handlers[event].append(fn)

    def emit(self, event: str, **kwargs: Any) -> None:
        for fn in self._handlers.get(event, []):
            try:
                fn(kwargs)
            except Exception:
                pass


bus = EventBus()
