"""Process-local bounded attempt limits for authentication entry points."""

import asyncio
import math
import threading
import time
from collections import deque

from starlette.concurrency import run_in_threadpool


def _limited(code, retry_after):
    from app.services.auth import AuthError

    return AuthError(429, code, "Please try again later.", retry_after=retry_after)


class AttemptLimiter:
    def __init__(self, capacity=10000, window=60, clock=time.monotonic):
        self.capacity = capacity
        self.window = window
        self.clock = clock
        self._events = {}
        self._lock = threading.Lock()

    def check(self, keys, limits):
        now = self.clock()
        with self._lock:
            for key in list(self._events):
                events = self._events[key]
                while events and events[0] <= now - self.window:
                    events.popleft()
                if not events:
                    del self._events[key]
            new_keys = set(keys) - self._events.keys()
            if len(self._events) + len(new_keys) > self.capacity:
                raise _limited("too_many_attempts", 1)
            retry = 0
            for key, limit in zip(keys, limits, strict=True):
                events = self._events.get(key, ())
                if len(events) >= limit:
                    retry = max(retry, max(1, math.ceil(events[0] + self.window - now)))
            if retry:
                raise _limited("too_many_attempts", retry)
            for key in keys:
                self._events.setdefault(key, deque()).append(now)

    def login(self, ip, email, account_limit=20, ip_limit=100):
        account = email.strip().casefold()
        self.check(
            (f"login:account:{account}", f"login:ip:{ip}"), (account_limit, ip_limit)
        )

    def registration(self, ip, limit=10):
        self.check((f"register:ip:{ip}",), (limit,))


class PasswordWorkGate:
    """Bound submitted CPU-heavy password work and reject excess work promptly."""

    def __init__(self, capacity=2):
        self._slots = threading.BoundedSemaphore(capacity)

    async def run(self, function, *args):
        if not self._slots.acquire(blocking=False):
            raise _limited("password_work_busy", 1)
        task = asyncio.create_task(run_in_threadpool(function, *args))

        def release_slot(completed):
            if not completed.cancelled():
                completed.exception()
            self._slots.release()

        task.add_done_callback(release_slot)
        return await asyncio.shield(task)
