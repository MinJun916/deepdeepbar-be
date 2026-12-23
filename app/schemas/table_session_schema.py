import uuid
from datetime import datetime

from pydantic import BaseModel, Field


class EnterTableRequest(BaseModel):
    table_number: int = Field(gt=0)


class TableSessionResponse(BaseModel):
    id: uuid.UUID
    table_number: int | None
    created_at: datetime
    checked_out_at: datetime | None
    checked_out_by_user_id: uuid.UUID | None
    checked_out_by_discord_user_id: str | None
    is_active: bool


class EnterTableResponse(TableSessionResponse):
    session_token: str


class ClosingResult(BaseModel):
    succeeded: int = 0
    failed_ids: list[uuid.UUID] = Field(default_factory=list)


class DiscordClosingResult(BaseModel):
    succeeded: int = 0
    failed_orders: list[uuid.UUID] = Field(default_factory=list)
    failed_sessions: list[uuid.UUID] = Field(default_factory=list)


class CloseAllTablesResponse(BaseModel):
    orders: ClosingResult = Field(default_factory=ClosingResult)
    sessions: ClosingResult = Field(default_factory=ClosingResult)
    discord: DiscordClosingResult = Field(default_factory=DiscordClosingResult)
