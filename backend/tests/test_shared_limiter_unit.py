import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from app.core.abuse import AttemptLimiter, SharedAttemptLimiter, bucket_id
from app.main import create_app
from app.services.auth import AuthError
from pymongo.errors import DuplicateKeyError, PyMongoError

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def labeled(label):
    error = PyMongoError("boom")
    error._error_labels = {label}
    return error


class FakeTransaction:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if exc_type:
            self.session.aborted += 1
        return False


class FakeSession:
    def __init__(self, commit_errors):
        self.commit_errors = list(commit_errors)
        self.aborted = 0
        self.commits = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def start_transaction(self, **kwargs):
        return FakeTransaction(self)

    async def commit_transaction(self):
        self.commits += 1
        if self.commit_errors:
            raise self.commit_errors.pop(0)


class FakeDatabase:
    """Scripted collection: each update call pops an outcome (doc or exception)."""

    def __init__(self, outcomes, commit_errors=()):
        self.outcomes = list(outcomes)
        self.calls = []
        self.sessions = []
        self.commit_errors = list(commit_errors)
        self.raw_collection = MagicMock()
        self.option_calls = []
        self.collection = MagicMock()
        self.raw_collection.with_options = self._with_options
        self.collection.find_one_and_update = self.update
        self.client = MagicMock()
        self.client.start_session = self.start_session

    def __getitem__(self, name):
        assert name == "abuse_attempts"
        return self.raw_collection

    def _with_options(self, **options):
        self.option_calls.append(options)
        return self.collection

    def start_session(self):
        session = FakeSession(self.commit_errors)
        self.sessions.append(session)
        return session

    async def update(self, flt, pipeline, **kwargs):
        self.calls.append((flt, pipeline, kwargs))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def admitted():
    return {"admitted": True, "events": [NOW], "now": NOW}


def denied(age=10, window=60):
    return {
        "admitted": False,
        "events": [NOW - timedelta(seconds=age)],
        "now": NOW,
    }


def run(coro):
    return asyncio.run(coro)


def make(outcomes, **kwargs):
    database = FakeDatabase(outcomes, **kwargs)
    return SharedAttemptLimiter(database, window=60), database


def test_ids_are_opaque_and_no_raw_values_stored():
    limiter, database = make([admitted(), admitted()])
    run(limiter.login("192.0.2.9", " Alice@Example.com ", 2, 3))
    stored = json.dumps(database.calls, default=str)
    assert "alice" not in stored.lower()
    assert "192.0.2.9" not in stored
    ids = {call[0]["_id"] for call in database.calls}
    assert ids == {
        bucket_id("login:account:alice@example.com"),
        bucket_id("login:ip:192.0.2.9"),
    }
    assert all(len(i) == 64 for i in ids)


def test_pipeline_uses_server_time_and_bounds_events_by_limit():
    limiter, database = make([admitted()])
    run(limiter.registration("192.0.2.1", 7))
    pipeline = json.dumps(database.calls[0][1])
    assert "$$NOW" in pipeline and '"$lt": [{"$size": "$events"}, 7]' in pipeline
    assert "expiresAt" in pipeline
    assert database.calls[0][2]["upsert"] is True


def test_single_key_denial_has_positive_retry_after():
    limiter, _ = make([denied(age=59.2)])
    with pytest.raises(AuthError) as caught:
        run(limiter.check(("social:search:1",), (1,)))
    assert caught.value.status == 429
    assert caught.value.retry_after >= 1
    limiter, _ = make([denied(age=500)])
    with pytest.raises(AuthError) as caught:
        run(limiter.check(("social:search:1",), (1,)))
    assert caught.value.retry_after == 1


def test_multi_key_denial_aborts_transaction_without_commit():
    limiter, database = make([admitted(), denied(age=30)])
    with pytest.raises(AuthError) as caught:
        run(limiter.login("192.0.2.1", "a@example.com", 1, 1))
    assert caught.value.status == 429 and caught.value.retry_after == 30
    session = database.sessions[0]
    assert session.aborted == 1 and session.commits == 0
    assert all(call[2]["session"] is not None for call in database.calls)


def test_multi_key_success_commits_once():
    limiter, database = make([admitted(), admitted()])
    run(limiter.login("192.0.2.1", "a@example.com"))
    assert database.sessions[0].commits == 1


def test_duplicate_first_upsert_is_retried_single_and_multi():
    limiter, database = make([DuplicateKeyError("dup"), admitted()])
    run(limiter.registration("192.0.2.1"))
    assert len(database.calls) == 2
    limiter, database = make(
        [admitted(), DuplicateKeyError("dup"), admitted(), admitted()]
    )
    run(limiter.login("192.0.2.1", "a@example.com"))
    assert len(database.sessions) == 2
    assert database.sessions[0].commits == 0 and database.sessions[1].commits == 1


def test_duplicate_retries_are_bounded():
    limiter, database = make([DuplicateKeyError("dup")] * 3)
    with pytest.raises(AuthError) as caught:
        run(limiter.registration("192.0.2.1"))
    assert caught.value.status == 503
    assert len(database.calls) == 3


def test_transient_transaction_error_retried_then_bounded():
    limiter, database = make(
        [labeled("TransientTransactionError"), admitted(), admitted()]
    )
    run(limiter.login("192.0.2.1", "a@example.com"))
    assert len(database.sessions) == 2
    limiter, database = make([labeled("TransientTransactionError")] * 3)
    with pytest.raises(AuthError) as caught:
        run(limiter.login("192.0.2.1", "a@example.com"))
    assert caught.value.status == 503 and len(database.sessions) == 3


def test_unknown_commit_retries_commit_only_never_readmits():
    limiter, database = make(
        [admitted(), admitted()],
        commit_errors=[labeled("UnknownTransactionCommitResult")] * 3,
    )
    with pytest.raises(AuthError) as caught:
        run(limiter.login("192.0.2.1", "a@example.com"))
    assert caught.value.status == 503
    assert caught.value.code == "operation_outcome_unknown"
    assert len(database.calls) == 2  # admission executed exactly once
    assert database.sessions[0].commits == 3
    assert len(database.sessions) == 1


def test_collection_uses_majority_write_concern_for_single_key_path():
    limiter, database = make([admitted()])
    assert len(database.option_calls) == 1
    assert database.option_calls[0]["write_concern"].document == {"w": "majority"}
    run(limiter.registration("192.0.2.1"))
    assert len(database.calls) == 1


def test_expiry_uses_max_event_and_pruning_is_order_independent():
    limiter, database = make([admitted()])
    run(limiter.registration("192.0.2.1"))
    pipeline = database.calls[0][1]
    expiry = json.dumps(pipeline[-1])
    assert '"$max": "$events"' in expiry and "$last" not in expiry
    # Pruning is a $filter over every element, never a head-only trim.
    assert "$filter" in json.dumps(pipeline[0])


def test_retry_after_uses_oldest_event_even_when_unsorted():
    doc = {
        "admitted": False,
        "events": [
            NOW - timedelta(seconds=5),
            NOW - timedelta(seconds=50),  # oldest, not first
            NOW - timedelta(seconds=20),
        ],
        "now": NOW,
    }
    limiter, _ = make([doc])
    with pytest.raises(AuthError) as caught:
        run(limiter.check(("social:search:1",), (3,)))
    assert caught.value.retry_after == 10
    limiter, _ = make([admitted(), doc])
    with pytest.raises(AuthError) as caught:
        run(limiter.login("192.0.2.1", "a@example.com", 3, 3))
    assert caught.value.retry_after == 10


@pytest.mark.parametrize(
    "window", [0, -1, True, None, "60", float("nan"), float("inf"), 0.0004]
)
def test_invalid_window_rejected(window):
    with pytest.raises(ValueError):
        SharedAttemptLimiter(FakeDatabase([]), window=window)


@pytest.mark.parametrize(
    "keys,limits",
    [
        ((), ()),
        (("a",), ()),
        (("a", "b"), (1,)),
        (("",), (1,)),
        ((None,), (1,)),
        (("a",), (0,)),
        (("a",), (-3,)),
        (("a",), (True,)),
        (("a",), (1.5,)),
        (("a",), ("2",)),
    ],
)
def test_invalid_keys_and_limits_rejected_before_database_use(keys, limits):
    limiter, database = make([])
    with pytest.raises(ValueError):
        run(limiter.check(keys, limits))
    assert database.calls == [] and database.sessions == []


def test_database_failure_fails_closed_without_memory_fallback():
    limiter, _ = make([PyMongoError("down")])
    with pytest.raises(PyMongoError):
        run(limiter.registration("192.0.2.1"))
    limiter, _ = make([PyMongoError("down")])
    with pytest.raises(PyMongoError):
        run(limiter.check(("social:x:1",), (5,)))


def test_create_app_defaults_to_shared_limiter_and_accepts_injection():
    settings = MagicMock()
    settings.AUTH_ABUSE_WINDOW_SECONDS = 60
    settings.AUTH_PASSWORD_WORK_CAPACITY = 2
    app = create_app(settings, MagicMock(), initialize_database=False)
    assert isinstance(app.state.abuse_limiter, SharedAttemptLimiter)
    helper = AttemptLimiter()
    app = create_app(
        settings, MagicMock(), initialize_database=False, abuse_limiter=helper
    )
    assert app.state.abuse_limiter is helper
