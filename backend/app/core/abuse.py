"""Attempt limits for authentication entry points.

SharedAttemptLimiter (MongoDB) is the production limiter. AttemptLimiter is a
process-local helper for explicitly injected unit tests only.
"""

import asyncio
import hashlib
import inspect
import math
import threading
import time
from collections import deque
from datetime import timedelta

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError
from pymongo.write_concern import WriteConcern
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


async def resolve(result):
    """Await async (shared) limiter results; sync helper limiters return None."""
    if inspect.isawaitable(result):
        await result


def bucket_id(key):
    """Opaque storage ID so raw emails/IPs never reach the database or logs."""
    return hashlib.sha256(key.encode()).hexdigest()


class SharedAttemptLimiter:
    """MongoDB-backed rolling-window admission shared by all workers.

    One document per opaque bucket holds at most ``limit`` admitted event
    timestamps. Each admission is a single server-side pipeline update using
    ``$$NOW`` (server clock), so concurrent workers cannot over-admit. Documents
    expire through a TTL index on ``expiresAt`` (expireAfterSeconds=0) and expired
    events are also pruned logically before every decision. Multi-key checks run
    in one transaction and abort entirely when any key is denied.

    There is no in-memory fallback: database failures propagate as PyMongoError
    (generic 503) so the limiter fails closed. Storage is naturally bounded by
    TTL expiry, so AttemptLimiter's capacity concept does not apply here.
    """

    COLLECTION = "abuse_attempts"
    ATTEMPTS = 3

    def __init__(self, database, window=60):
        if (
            isinstance(window, bool)
            or not isinstance(window, (int, float))
            or not math.isfinite(window)
            or int(window * 1000) < 1
        ):
            raise ValueError("Limiter window must be a positive number of seconds")
        self.database = database
        # Majority write concern makes single-key admissions survive primary
        # failover (transactions already request it explicitly).
        self.collection = database[self.COLLECTION].with_options(
            write_concern=WriteConcern("majority")
        )
        self.window = window

    def _pipeline(self, limit):
        window_ms = int(self.window * 1000)
        return [
            {
                "$set": {
                    "events": {
                        "$filter": {
                            "input": {"$ifNull": ["$events", []]},
                            "as": "event",
                            "cond": {
                                "$gt": [
                                    "$$event",
                                    {"$subtract": ["$$NOW", window_ms]},
                                ]
                            },
                        }
                    }
                }
            },
            {
                "$set": {
                    "now": "$$NOW",
                    "admitted": {"$lt": [{"$size": "$events"}, limit]},
                }
            },
            {
                "$set": {
                    "events": {
                        "$cond": [
                            "$admitted",
                            {"$concatArrays": ["$events", ["$$NOW"]]},
                            "$events",
                        ]
                    }
                }
            },
            {
                "$set": {
                    "expiresAt": {
                        "$dateAdd": {
                            # Event order is not guaranteed to be chronological
                            # ($$NOW can be computed before a lock is acquired),
                            # so expire relative to the newest timestamp.
                            "startDate": {"$ifNull": [{"$max": "$events"}, "$$NOW"]},
                            "unit": "millisecond",
                            "amount": window_ms,
                        }
                    }
                }
            },
        ]

    async def _consume(self, bucket, limit, session=None):
        """Return None when admitted, else the positive Retry-After seconds."""
        doc = await self.collection.find_one_and_update(
            {"_id": bucket},
            self._pipeline(limit),
            upsert=True,
            return_document=ReturnDocument.AFTER,
            session=session,
        )
        if doc["admitted"]:
            return None
        # Oldest event frees a slot first; array order is not trusted.
        wait = min(doc["events"]) + timedelta(seconds=self.window) - doc["now"]
        return max(1, math.ceil(wait.total_seconds()))

    @staticmethod
    def _validate(keys, limits):
        if not keys or not limits:
            raise ValueError("Limiter requires at least one key and limit")
        if len(keys) != len(limits):
            raise ValueError("Limiter keys and limits must have equal length")
        if any(not isinstance(key, str) or not key for key in keys):
            raise ValueError("Limiter keys must be non-empty strings")
        if any(
            isinstance(limit, bool) or not isinstance(limit, int) or limit < 1
            for limit in limits
        ):
            raise ValueError("Limiter limits must be positive integers")

    async def check(self, keys, limits):
        keys, limits = tuple(keys), tuple(limits)
        self._validate(keys, limits)
        pairs = sorted(
            (bucket_id(key), limit) for key, limit in zip(keys, limits, strict=True)
        )
        if len({bucket for bucket, _ in pairs}) != len(pairs):
            raise ValueError("Duplicate limiter keys")
        if len(pairs) == 1:
            await self._check_single(*pairs[0])
        else:
            await self._check_many(pairs)

    async def _check_single(self, bucket, limit):
        # One atomic document update: a retry after DuplicateKeyError (lost
        # concurrent first-upsert race) is safe because that update applied nothing.
        for attempt in range(self.ATTEMPTS):
            try:
                retry = await self._consume(bucket, limit)
                break
            except DuplicateKeyError:
                if attempt == self.ATTEMPTS - 1:
                    raise _busy() from None
        if retry:
            raise _limited("too_many_attempts", retry)

    async def _check_many(self, pairs):
        for attempt in range(self.ATTEMPTS):
            try:
                async with self.database.client.start_session() as tx:
                    async with await tx.start_transaction(
                        write_concern=WriteConcern("majority"),
                        max_commit_time_ms=5000,
                    ):
                        retries = [
                            await self._consume(bucket, limit, tx)
                            for bucket, limit in pairs
                        ]
                        if any(retries):
                            # Raising aborts the transaction: no partial consumption.
                            raise _limited(
                                "too_many_attempts", max(filter(None, retries))
                            )
                        await self._commit(tx)
                        return
            except DuplicateKeyError:
                # Aborted before commit, so nothing was consumed; safe to retry.
                pass
            except PyMongoError as exc:
                if not exc.has_error_label("TransientTransactionError"):
                    raise
            if attempt < self.ATTEMPTS - 1:
                await asyncio.sleep(0.01 * (attempt + 1))
        raise _busy()

    async def _commit(self, tx):
        for commit_attempt in range(self.ATTEMPTS):
            try:
                await tx.commit_transaction()
                return
            except PyMongoError as exc:
                if not exc.has_error_label("UnknownTransactionCommitResult"):
                    raise
                if commit_attempt == self.ATTEMPTS - 1:
                    # Never re-run the admission: it may already have committed,
                    # so report an ambiguous outcome rather than a retryable busy.
                    from app.services.auth import operation_outcome_unknown

                    raise operation_outcome_unknown() from exc

    async def login(self, ip, email, account_limit=20, ip_limit=100):
        account = email.strip().casefold()
        await self.check(
            (f"login:account:{account}", f"login:ip:{ip}"), (account_limit, ip_limit)
        )

    async def registration(self, ip, limit=10):
        await self.check((f"register:ip:{ip}",), (limit,))


def _busy():
    from app.services.auth import AuthError

    return AuthError(503, "database_busy", "Please try again.")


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
