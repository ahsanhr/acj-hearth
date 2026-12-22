"""Explicit, serialized, versioned MongoDB schema migrations."""

import asyncio
import sys
import uuid
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.database import close_database_connection, db
from app.models.user import UserModel

LATEST_SCHEMA_VERSION = 4
_LOCK_LEASE = timedelta(minutes=2)


async def _migration_v1(database):
    """Install the canonical indexes used by the existing application schema."""
    async for user in database.users.find({}):
        try:
            UserModel.model_validate(user)
        except ValidationError:
            raise RuntimeError(
                "Stored account does not match the canonical user model"
            ) from None
    obsolete_fields = {"firstName", "lastName", "userID", "username", "password"}
    for name, index in (await database.users.index_information()).items():
        if any(field in obsolete_fields for field, _ in index["key"]):
            await database.users.drop_index(name)
    await database.users.create_index("email", unique=True)
    await database.sessions.create_index("session_id", unique=True)
    await database.sessions.create_index("refresh_token_hash", unique=True)
    await database.sessions.create_index(
        [("user_id", 1), ("created_at", 1), ("session_id", 1)]
    )
    await database.sessions.create_index("expires_at", expireAfterSeconds=0)

    owner_keys = [("boardID", 1), ("ownerID", 1)]
    owner_filter = {"ownerID": {"$type": "objectId"}}
    for name, index in (await database.todo_lists.index_information()).items():
        if index["key"] == owner_keys and (
            not index.get("unique")
            or index.get("partialFilterExpression") != owner_filter
        ):
            await database.todo_lists.drop_index(name)
    await database.todo_lists.create_index(
        owner_keys, unique=True, partialFilterExpression=owner_filter
    )
    await database.boards.create_index("createdBy")
    await database.boards.create_index("members")
    await database.boards.create_index([("createdBy", 1), ("_id", 1)])
    await database.boards.create_index([("members", 1), ("_id", 1)])
    await database.todo_lists.create_index("boardID")
    await database.todo_lists.create_index([("boardID", 1), ("_id", 1)])
    await database.todo_lists.create_index("ownerID")
    await database.tasks.create_index("listID")
    await database.tasks.create_index([("listID", 1), ("_id", 1)])
    await database.messages.create_index([("listID", 1), ("createdAt", 1), ("_id", 1)])
    await database.messages.create_index("userID")
    await database.board_invitations.create_index("token_hash", unique=True)
    await database.board_invitations.create_index("expiresAt", expireAfterSeconds=0)
    await database.board_invitations.create_index("boardID")


async def _migration_v2(database):
    """Indexes for exact case-insensitive discovery and bounded social inboxes."""
    await database.users.create_index(
        [("name", 1), ("disabled", 1), ("_id", 1)],
        name="social_name_lookup",
        collation={"locale": "en", "strength": 2},
    )
    await database.friendships.create_index(
        [("leftID", 1), ("rightID", 1)], unique=True
    )
    for field in ("leftID", "rightID"):
        await database.friendships.create_index([(field, 1), ("status", 1), ("_id", 1)])
    await database.friendships.create_index("expiresAt", expireAfterSeconds=0)
    await database.direct_board_invitations.create_index(
        [("boardID", 1), ("recipientID", 1)], unique=True
    )
    for field in ("recipientID", "senderID"):
        await database.direct_board_invitations.create_index(
            [(field, 1), ("status", 1), ("_id", 1)]
        )
    await database.direct_board_invitations.create_index(
        "expiresAt", expireAfterSeconds=0
    )


async def _migration_v3(database):
    await database.user_blocks.create_index(
        [("blockerID", 1), ("blockedID", 1)], unique=True
    )
    await database.user_blocks.create_index([("blockerID", 1), ("_id", 1)])
    await database.user_blocks.create_index("blockedID")
    for field in ("leftID", "rightID"):
        await database.friendships.create_index(
            [(field, 1), ("status", 1), ("readAt", 1)]
        )
    await database.direct_board_invitations.create_index(
        [("recipientID", 1), ("status", 1), ("readAt", 1)]
    )


async def _migration_v4(database):
    """Shared admission buckets and a separate, indexed name-search projection."""
    from app.core.name_search import rebuild_search

    await database.abuse_attempts.create_index("expiresAt", expireAfterSeconds=0)
    await database.user_search.create_index(
        [("search_grams", 1), ("_id", 1)],
        name="social_substring_lookup",
        collation={"locale": "simple"},
    )
    await rebuild_search(database)


MIGRATIONS = (
    (1, _migration_v1),
    (2, _migration_v2),
    (3, _migration_v3),
    (4, _migration_v4),
)


async def _acquire_lock(database, owner, timeout=300):
    locks = database.schema_migration_locks
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        now = datetime.now(UTC)
        try:
            acquired = await locks.find_one_and_update(
                {
                    "_id": "migration",
                    "$or": [
                        {"expires_at": {"$lte": now}},
                        {"expires_at": {"$exists": False}},
                    ],
                },
                {"$set": {"owner": owner, "expires_at": now + _LOCK_LEASE}},
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            # An active lock makes the upsert collide on _id; all other errors
            # should surface instead of pretending migration ownership.
            acquired = None
        if acquired and acquired.get("owner") == owner:
            return
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError("Timed out waiting for database migration lock")
        await asyncio.sleep(0.1)


async def _renew_lock(database, owner, stop):
    locks = database.schema_migration_locks
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=20)
        except TimeoutError:
            result = await locks.update_one(
                {"_id": "migration", "owner": owner},
                {"$set": {"expires_at": datetime.now(UTC) + _LOCK_LEASE}},
            )
            if not result.matched_count:
                raise RuntimeError("Database migration lock was lost") from None


async def apply_migrations(database=None):
    database = db if database is None else database
    owner = uuid.uuid4().hex
    await _acquire_lock(database, owner)
    stop = asyncio.Event()
    heartbeat = asyncio.create_task(_renew_lock(database, owner, stop))
    try:
        versions = database.schema_migrations
        for version, migration in MIGRATIONS:
            if heartbeat.done():
                heartbeat.result()
            marker = await versions.find_one({"_id": version})
            if marker:
                continue
            await migration(database)
            if heartbeat.done():
                heartbeat.result()
            lock = await database.schema_migration_locks.find_one(
                {"_id": "migration", "owner": owner}
            )
            if not lock or lock["expires_at"] <= datetime.now(UTC):
                raise RuntimeError("Database migration lock was lost")
            # The marker is the commit record and is written only after all DDL
            # and validation succeed. Failed runs retry the idempotent migration.
            await versions.insert_one({"_id": version, "applied_at": datetime.now(UTC)})
    finally:
        migration_failed = sys.exc_info()[0] is not None
        stop.set()
        try:
            try:
                await heartbeat
            except Exception:
                if not migration_failed:
                    raise
        finally:
            await database.schema_migration_locks.delete_one(
                {"_id": "migration", "owner": owner}
            )


async def verify_database_schema(database=None):
    database = db if database is None else database
    marker = await database.schema_migrations.find_one(
        {"_id": LATEST_SCHEMA_VERSION}, {"_id": 1}
    )
    if not marker:
        raise RuntimeError(
            "Database schema is not migrated; run `python -m app.core.migrations`"
        )
    return True


async def main():
    try:
        await apply_migrations()
    finally:
        await close_database_connection()


def run_cli():
    try:
        asyncio.run(main())
    except Exception as exc:
        # Migration failures can contain document values (e.g. duplicate emails).
        # Public deployment logs record only the exception type.
        print(f"Database migration failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli())
