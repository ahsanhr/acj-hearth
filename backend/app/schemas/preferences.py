from pydantic import BaseModel, ConfigDict, Field


class AccountPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    allow_board_adds: bool = Field(strict=True)
