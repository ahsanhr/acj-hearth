from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.models.base import PyObjectId


class SocialPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    discoverable: bool = Field(default=True, strict=True)
    allow_friend_requests: bool = Field(default=True, strict=True)
    board_invites: Literal["friends", "anyone", "nobody"] = "friends"
    onboarding_completed: bool = Field(default=False, strict=True)


class PersonTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)
    user_id: PyObjectId


class SeenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)
    id: PyObjectId
    createdAt: AwareDatetime


class SeenNotifications(BaseModel):
    model_config = ConfigDict(extra="forbid")
    friend_requests: list[SeenRequest] = Field(default_factory=list, max_length=100)
    board_invitations: list[SeenRequest] = Field(default_factory=list, max_length=100)
