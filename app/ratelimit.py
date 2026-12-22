"""Einfaches Rate-Limiting im Arbeitsspeicher.

Gilt nur für einen Prozess. Die App läuft bewusst mit genau einem Worker.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Deque, Dict

_MAX_KEYS = 10_000


class RateLimiter:
    def __init__(self) -> None:
        # Pro Schlüssel die Ablaufzeiten der Ereignisse. So räumt ein Schlüssel mit kurzem
        # Zeitfenster nie die Zähler eines anderen mit längerem Fenster weg.
        self._events: Dict[str, Deque[float]] = {}
        self._lock = threading.Lock()

    def _active(self, key: str, now: float) -> int:
        events = self._events.get(key)
        if events is None:
            return 0
        while events and events[0] <= now:
            events.popleft()
        if not events:
            del self._events[key]
            return 0
        return len(events)

    def _append(self, key: str, window: float, now: float) -> None:
        if len(self._events) > _MAX_KEYS:
            for k in list(self._events):
                self._active(k, now)
        self._events.setdefault(key, deque()).append(now + window)

    def blocked(self, key: str, limit: int, window: float) -> bool:
        with self._lock:
            return self._active(key, time.monotonic()) >= limit

    def add(self, key: str, window: float) -> None:
        with self._lock:
            self._append(key, window, time.monotonic())

    def acquire(self, *rules: "tuple[str, int, float]") -> bool:
        """Prüft mehrere Grenzen (Schlüssel, Limit, Fenster) und zählt den Versuch in einem Schritt.

        So kommen gleichzeitige Anfragen nicht gemeinsam am Limit vorbei. Ist eine Grenze erreicht,
        wird nichts gezählt und False zurückgegeben.
        """
        now = time.monotonic()
        with self._lock:
            if any(self._active(key, now) >= limit for key, limit, _ in rules):
                return False
            for key, _, window in rules:
                self._append(key, window, now)
            return True

    def release(self, key: str) -> None:
        """Nimmt den jüngsten gezählten Versuch zurück (er war erfolgreich)."""
        with self._lock:
            events = self._events.get(key)
            if events:
                events.pop()
                if not events:
                    del self._events[key]

    def clear(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)

    def reset_all(self) -> None:
        with self._lock:
            self._events.clear()


limiter = RateLimiter()
