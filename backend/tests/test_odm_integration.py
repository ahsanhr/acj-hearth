"""Real Beanie/PyMongo behavior; requires TEST_MONGODB_URI replica set."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.core.odm import (
    _key,
    _registry,
    find_many,
    find_one,
    initialize_odm,
    insert_one,
    release_odm,
)
from app.models.note_position import NotePosition
from bson import ObjectId

pytestmark = pytest.mark.integration


def test_beanie_crud_isolation_models_and_transaction_rollback(api):
    http, primary = api
    secondary = primary.client[f"hearth_odm_{uuid.uuid4().hex[:16]}"]

    async def run():
        await initialize_odm(primary)
        await initialize_odm(secondary)
        try:
            families = [
                _registry[_key(primary)].documents,
                _registry[_key(secondary)].documents,
            ]
            results = []
            for db, docs, label in zip(
                (primary, secondary), families, ("first", "second"), strict=True
            ):
                stamp = datetime.now(UTC)
                user = await insert_one(
                    db,
                    "users",
                    {
                        "name": f"ODM {label}",
                        "email": f"odm-{label}-{uuid.uuid4().hex[:10]}@example.com",
                        "password_hash": "$argon2id$stored-hash",
                        "email_verified": False,
                        "disabled": False,
                        "auth_version": 0,
                        "auth_serial": 0,
                    },
                )
                assert user.acknowledged and isinstance(user.inserted_id, ObjectId)
                account = await find_one(db, "users", {"_id": user.inserted_id})
                assert account["_id"] == user.inserted_id
                assert "_class_id" not in account and "revision_id" not in account

                board = await insert_one(
                    db,
                    "boards",
                    {"boardName": "ODM board", "createdBy": user.inserted_id},
                )
                todo = await insert_one(
                    db,
                    "todo_lists",
                    {
                        "boardID": board.inserted_id,
                        "ownerID": user.inserted_id,
                        "title": "ODM list",
                        "position": NotePosition(x=10, y=20),
                    },
                )
                # Simulate a legacy stored task without fields added by newer
                # model defaults; ODM reads must not invent those fields.
                task = await db.tasks.insert_one(
                    {
                        "listID": todo.inserted_id,
                        "title": "Due date",
                        "dueDate": "2026-01-02",
                    }
                )
                message = await insert_one(
                    db,
                    "messages",
                    {
                        "listID": todo.inserted_id,
                        "userID": user.inserted_id,
                        "message": "Hello",
                        "createdAt": stamp,
                    },
                )
                tombstone = await insert_one(
                    db,
                    "messages",
                    {
                        "listID": todo.inserted_id,
                        "userID": None,
                        "message": "message deleted",
                        "createdAt": stamp,
                        "deleted": True,
                    },
                )
                session = await insert_one(
                    db,
                    "sessions",
                    {
                        "session_id": f"session-{label}",
                        "user_id": user.inserted_id,
                        "created_at": stamp,
                        "expires_at": stamp,
                        "refresh_expires_at": stamp,
                        "refresh_token_hash": f"refresh-{label}",
                    },
                )
                invitation = await insert_one(
                    db,
                    "board_invitations",
                    {
                        "boardID": board.inserted_id,
                        "createdBy": user.inserted_id,
                        "token_hash": f"invite-{label}",
                        "createdAt": stamp,
                        "expiresAt": stamp,
                        "revoked": False,
                    },
                )

                task_record = await find_one(db, "tasks", {"_id": task.inserted_id})
                assert task_record["dueDate"] == "2026-01-02"
                assert (
                    "description" not in task_record and "completed" not in task_record
                )
                tomb = await find_one(db, "messages", {"_id": tombstone.inserted_id})
                assert tomb["userID"] is None and tomb["deleted"] is True
                assert "_class_id" not in tomb and "revision_id" not in tomb
                assert await find_many(
                    db,
                    "messages",
                    {"listID": todo.inserted_id},
                    sort=[("createdAt", 1), ("_id", 1)],
                    limit=2,
                )
                keyset_page = await find_many(
                    db,
                    "messages",
                    {
                        "listID": todo.inserted_id,
                        "createdAt": {"$gt": stamp - timedelta(seconds=1)},
                    },
                    sort=[("createdAt", 1), ("_id", 1)],
                    limit=10,
                )
                assert len(keyset_page) == 2

                assert docs["users"].get_pymongo_collection().database.name == db.name
                assert docs[
                    "users"
                ].get_pymongo_collection().write_concern.document == {"w": "majority"}
                for collection, record_id in (
                    ("boards", board.inserted_id),
                    ("todo_lists", todo.inserted_id),
                    ("tasks", task.inserted_id),
                    ("messages", message.inserted_id),
                    ("messages", tombstone.inserted_id),
                    ("sessions", session.inserted_id),
                    ("board_invitations", invitation.inserted_id),
                ):
                    raw = await db[collection].find_one({"_id": record_id})
                    assert "_class_id" not in raw and "revision_id" not in raw
                    assert "id" not in raw
                    datetime_fields = {
                        "boards": ("createdAt",),
                        "messages": ("createdAt",),
                        "sessions": ("created_at", "expires_at", "refresh_expires_at"),
                        "board_invitations": ("createdAt", "expiresAt"),
                    }.get(collection, ())
                    for field in datetime_fields:
                        assert isinstance(raw[field], datetime), (
                            collection,
                            field,
                            type(raw[field]),
                        )
                results.append((db, user.inserted_id))

            # `skip_indexes=True` leaves the new secondary database's collections
            # with only MongoDB's automatic `_id_` index.
            for collection in (
                secondary.users,
                secondary.boards,
                secondary.todo_lists,
                secondary.tasks,
                secondary.messages,
                secondary.sessions,
                secondary.board_invitations,
            ):
                assert set(await collection.index_information()) == {"_id_"}

            # Both generated families remain independently bound after both init calls.
            for db, user_id in results:
                assert await find_one(db, "users", {"_id": user_id})
                assert (
                    _registry[_key(db)]
                    .documents["users"]
                    .get_pymongo_collection()
                    .database.name
                    == db.name
                )

            session = primary.client.start_session()
            rollback_email = f"rollback-{uuid.uuid4().hex[:10]}@example.com"
            try:
                with pytest.raises(RuntimeError, match="rollback probe"):
                    async with await session.start_transaction():
                        await insert_one(
                            primary,
                            "users",
                            {
                                "name": "Rollback",
                                "email": rollback_email,
                                "password_hash": "$argon2id$rollback",
                                "email_verified": False,
                                "disabled": False,
                                "auth_version": 0,
                                "auth_serial": 0,
                            },
                            session=session,
                        )
                        raise RuntimeError("rollback probe")
            finally:
                await session.end_session()
            assert await find_one(primary, "users", {"email": rollback_email}) is None
        finally:
            release_odm(primary)
            release_odm(secondary)
            await primary.client.drop_database(secondary.name)

    http.portal.call(run)
