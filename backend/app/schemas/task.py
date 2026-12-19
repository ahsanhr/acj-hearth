from datetime import date

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    title: str = Field(min_length=1, max_length=128, strict=True)
    description: str = Field(default="", max_length=5000, strict=True)
    dueDate: date | None = None

    @field_validator("title", mode="before")
    @classmethod
    def trim_title(cls, value):
        return value.strip() if isinstance(value, str) else value


class TaskUpdate(BaseModel):
    model_config = TaskCreate.model_config
    title: str | None = Field(default=None, min_length=1, max_length=128, strict=True)
    description: str | None = Field(default=None, max_length=5000, strict=True)
    completed: bool | None = Field(default=None, strict=True)
    dueDate: date | None = None

    @field_validator("title", "description", "completed", mode="before")
    @classmethod
    def reject_null(cls, value):
        if value is None:
            raise ValueError("Only the due date may be cleared")
        return value

    @field_validator("title", mode="before")
    @classmethod
    def trim_title(cls, value):
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def require_changes(self):
        if not self.model_fields_set:
            raise ValueError("An update is required")
        return self
