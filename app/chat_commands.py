"""채팅 입력. 요청 해시에 사용하는 필드 순서를 보존한다."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID
    expectedVersion: int = Field(strict=True, ge=0)
    text: str = Field(min_length=1, max_length=200)


class SpectatorMessage(Message):
    battleId: UUID
