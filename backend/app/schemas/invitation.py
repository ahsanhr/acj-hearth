from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints


class InvitationAccept(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    token: Annotated[str, StringConstraints(min_length=1, max_length=512, strict=True)]
