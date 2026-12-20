from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.base import PyObjectId


class SocialPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    discoverable: bool = Field(default=True, strict=True)
    allow_friend_requests: bool = Field(default=True, strict=True)
    board_invites: Literal["friends", "anyone", "nobody"] = "friends"


class PersonTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)
    user_id: PyObjectId
