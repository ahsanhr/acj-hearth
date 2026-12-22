"""Blueprint schemas used to build database-scoped Beanie Document families."""

from datetime import date, datetime
from typing import Any, Literal

from beanie import Document, PydanticObjectId
from pydantic import ConfigDict, Field, create_model, field_validator, model_validator

from app.models.board import Board
from app.models.message import Message
from app.models.task import Task
from app.models.todo_list import TodoList
from app.models.user import UserModel


class SessionRecord(Document):
    session_id: str
    user_id: PydanticObjectId
    created_at: datetime
    expires_at: datetime
    refresh_expires_at: datetime
    refresh_token_hash: str

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class InvitationRecord(Document):
    boardID: PydanticObjectId
    token_hash: str
    createdBy: PydanticObjectId
    expiresAt: datetime
    revoked: bool = False
    createdAt: datetime

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class SocialPreferencesRecord(Document):
    discoverable: bool = Field(default=True, strict=True)
    allow_friend_requests: bool = Field(default=True, strict=True)
    board_invites: Literal["friends", "anyone", "nobody"] = "friends"
    onboarding_completed: bool = Field(default=False, strict=True)


class BoardPreferencesRecord(Document):
    allowInviteLinks: bool = Field(default=True, strict=True)


class FriendshipRecord(Document):
    leftID: PydanticObjectId
    rightID: PydanticObjectId
    requestedBy: PydanticObjectId
    status: Literal["pending", "accepted", "declined", "cancelled", "removed"]
    createdAt: datetime
    updatedAt: datetime
    expiresAt: datetime | None = None
    readAt: datetime | None = None

    @model_validator(mode="after")
    def canonical_pair(self):
        if self.leftID >= self.rightID or self.requestedBy not in {
            self.leftID,
            self.rightID,
        }:
            raise ValueError(
                "A friendship requires a sorted, distinct participant pair"
            )
        if self.status == "pending" and self.expiresAt is None:
            raise ValueError("Pending friend requests require an expiry")
        return self


class DirectInvitationRecord(Document):
    boardID: PydanticObjectId
    senderID: PydanticObjectId
    recipientID: PydanticObjectId
    status: Literal["pending", "accepted", "declined", "cancelled"]
    createdAt: datetime
    updatedAt: datetime
    expiresAt: datetime
    readAt: datetime | None = None

    @model_validator(mode="after")
    def distinct_participants(self):
        if self.senderID == self.recipientID:
            raise ValueError("Board invitations require distinct sender and recipient")
        return self


class UserBlockRecord(Document):
    blockerID: PydanticObjectId
    blockedID: PydanticObjectId
    createdAt: datetime

    @model_validator(mode="after")
    def distinct_people(self):
        if self.blockerID == self.blockedID:
            raise ValueError("An account cannot block itself")
        return self


class UserSearchRecord(Document):
    """Private name projection kept outside the canonical account record."""

    name: str
    search_name: str
    search_grams: list[str]


_DTO_BLUEPRINTS = {
    "users": UserModel,
    "boards": Board,
    "todo_lists": TodoList,
    "tasks": Task,
    "messages": Message,
    "sessions": SessionRecord,
    "board_invitations": InvitationRecord,
    "board_preferences": BoardPreferencesRecord,
    "social_preferences": SocialPreferencesRecord,
    "friendships": FriendshipRecord,
    "direct_board_invitations": DirectInvitationRecord,
    "user_blocks": UserBlockRecord,
    "user_search": UserSearchRecord,
}
_DOC_CONFIG = ConfigDict(
    arbitrary_types_allowed=True,
    populate_by_name=True,
    extra="forbid",
    hide_input_in_errors=True,
    validate_assignment=True,
)


def _model_validators(blueprint: type) -> dict[str, Any]:
    decorators = blueprint.__pydantic_decorators__
    result = {}
    for name, decorator in decorators.field_validators.items():
        if name not in blueprint.__dict__:
            continue
        function = decorator.func
        function = getattr(function, "__func__", function)
        result[name] = field_validator(
            *decorator.info.fields,
            mode=decorator.info.mode,
            check_fields=decorator.info.check_fields,
        )(classmethod(function))
    for name, decorator in decorators.model_validators.items():
        if name not in blueprint.__dict__:
            continue
        result[name] = model_validator(mode=decorator.info.mode)(decorator.func)
    return result


def make_document_family(suffix: str) -> dict[str, type[Document]]:
    """Create isolated Beanie models without document inheritance/discriminators.

    Beanie binds collection/database state on Document classes. Each database
    therefore receives distinct generated classes instead of sharing global
    collection bindings across database instances.
    """
    family: dict[str, type[Document]] = {}
    for collection, blueprint in _DTO_BLUEPRINTS.items():
        fields = {
            name: (field.annotation, field)
            for name, field in blueprint.model_fields.items()
        }
        fields["id"] = (
            PydanticObjectId | None,
            Field(default=None, alias="_id"),
        )
        model = create_model(
            f"{blueprint.__name__}Document_{suffix}",
            __base__=Document,
            __module__=__name__,
            __config__=_DOC_CONFIG,
            __validators__=_model_validators(blueprint),
            **fields,
        )
        # Each model gets a collection name, but no is_root inheritance marker:
        # otherwise Beanie writes `_class_id` and groups child models together.
        model.Settings = type(
            "Settings",
            (),
            {
                "name": collection,
                "bson_encoders": {
                    datetime: lambda value: value,
                    date: lambda value: value.isoformat(),
                },
            },
        )
        family[collection] = model
    return family
