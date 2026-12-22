import asyncio
from datetime import UTC, datetime

import pytest
from app.core import migrations
from app.core.migrations import apply_migrations, verify_database_schema
from pymongo.errors import DuplicateKeyError


class Versions:
    def __init__(self):
        self.rows = {}
        self.reads = 0

    async def find_one(self, query, projection=None):
        self.reads += 1
        return self.rows.get(query["_id"])

    async def insert_one(self, row):
        if row["_id"] in self.rows:
            raise DuplicateKeyError("duplicate migration marker")
        self.rows[row["_id"]] = row


class Locks:
    def __init__(self):
        self.row = None
        self.guard = asyncio.Lock()

    async def find_one_and_update(self, query, update, **kwargs):
        async with self.guard:
            now = datetime.now(UTC)
            if self.row and self.row["expires_at"] > now:
                raise DuplicateKeyError("migration lock held")
            self.row = {"_id": "migration", **update["$set"]}
            return self.row.copy()

    async def find_one(self, query):
        if self.row and self.row["owner"] == query.get("owner"):
            return self.row.copy()
        return None

    async def update_one(self, query, update):
        async with self.guard:
            if self.row and self.row["owner"] == query["owner"]:
                self.row.update(update["$set"])
                return type("Result", (), {"matched_count": 1})()
            return type("Result", (), {"matched_count": 0})()

    async def delete_one(self, query):
        async with self.guard:
            if self.row and self.row["owner"] == query["owner"]:
                self.row = None


class Database:
    def __init__(self):
        self.schema_migrations = Versions()
        self.schema_migration_locks = Locks()


def test_migration_markers_skip_completed_version(monkeypatch):
    database = Database()
    calls = []

    async def migration(_database):
        calls.append(_database)

    database.schema_migrations.rows[1] = {"_id": 1}
    monkeypatch.setattr(migrations, "MIGRATIONS", ((1, migration),))
    asyncio.run(apply_migrations(database))
    assert calls == []


def test_failed_migration_does_not_mark_version_and_can_retry(monkeypatch):
    database = Database()
    calls = []

    async def migration(_database):
        calls.append(None)
        if len(calls) == 1:
            raise RuntimeError("partial migration failure")

    monkeypatch.setattr(migrations, "MIGRATIONS", ((1, migration),))
    with pytest.raises(RuntimeError, match="partial migration failure"):
        asyncio.run(apply_migrations(database))
    assert database.schema_migrations.rows == {}
    assert database.schema_migration_locks.row is None
    asyncio.run(apply_migrations(database))
    assert len(calls) == 2
    assert database.schema_migrations.rows[1]["_id"] == 1


def test_concurrent_apply_runs_migration_once_under_lock(monkeypatch):
    database = Database()
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def migration(_database):
        calls.append(None)
        entered.set()
        await release.wait()

    monkeypatch.setattr(migrations, "MIGRATIONS", ((1, migration),))

    async def run():
        first = asyncio.create_task(apply_migrations(database))
        await entered.wait()
        second = asyncio.create_task(apply_migrations(database))
        await asyncio.sleep(0.2)
        release.set()
        await asyncio.gather(first, second)

    asyncio.run(run())
    assert calls == [None]
    assert database.schema_migrations.rows[1]["_id"] == 1


def test_schema_verification_is_a_single_marker_read():
    database = Database()
    with pytest.raises(RuntimeError, match="not migrated"):
        asyncio.run(verify_database_schema(database))
    assert database.schema_migrations.reads == 1
    database.schema_migrations.rows[migrations.LATEST_SCHEMA_VERSION] = {
        "_id": migrations.LATEST_SCHEMA_VERSION
    }
    assert asyncio.run(verify_database_schema(database)) is True
    assert database.schema_migrations.reads == 2


def test_migration_cli_failure_hides_document_values(monkeypatch, capsys):
    async def fail():
        raise RuntimeError("duplicate email: private@example.com password=secret")

    monkeypatch.setattr(migrations, "main", fail)
    assert migrations.run_cli() == 1
    captured = capsys.readouterr()
    assert captured.err == "Database migration failed (RuntimeError).\n"
    assert "private@example.com" not in captured.err
    assert "secret" not in captured.err
