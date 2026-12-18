from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from app.models.base import PyObjectId


class MessageUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    message: str = Field(min_length=1, max_length=5000, strict=True)

    @field_validator("message")
    @classmethod
    def nonblank_message(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Message must contain non-whitespace text")
        return value


class MessageCreate(MessageUpdate):
    model_config = ConfigDict(
        arbitrary_types_allowed=True, extra="forbid", hide_input_in_errors=True
    )
    replyTo: PyObjectId | None = None


class MessageCursor(BaseModel):
    """Self-contained position; deletion of the anchor does not invalidate it."""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")
    listID: PyObjectId
    id: PyObjectId
    createdAt: AwareDatetime
