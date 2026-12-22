from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.base import PyObjectId


class BoardCreate(BaseModel):
    model_config = ConfigDict(
        arbitrary_types_allowed=True, extra="forbid", hide_input_in_errors=True
    )
    boardName: str = Field(min_length=1, max_length=128, strict=True)
    createdBy: PyObjectId
    members: list[PyObjectId] = Field(default_factory=list, max_length=1000)

    @field_validator("boardName", mode="before")
    @classmethod
    def trim_board_name(cls, value):
        return value.strip() if isinstance(value, str) else value


class BoardUpdate(BaseModel):
    model_config = BoardCreate.model_config
    boardName: str | None = Field(
        default=None, min_length=1, max_length=128, strict=True
    )
    members: list[PyObjectId] | None = Field(default=None, max_length=1000)
    allowInviteLinks: bool | None = Field(default=None, strict=True)

    @field_validator("boardName", "members", "allowInviteLinks", mode="before")
    @classmethod
    def reject_null(cls, value):
        if value is None:
            raise ValueError("Board fields cannot be null")
        return value

    @field_validator("boardName", mode="before")
    @classmethod
    def trim_board_name(cls, value):
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def require_changes(self):
        if not self.model_fields_set:
            raise ValueError("An update is required")
        return self
