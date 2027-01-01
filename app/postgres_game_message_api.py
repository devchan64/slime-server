"""인증된 모험가만 사용하는 개인 메시지 HTTP 경계. 공개 상태에는 본문을 넣지 않는다."""

from secrets import randbits
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from psycopg.errors import LockNotAvailable
from pydantic import BaseModel, ConfigDict, Field

from app import rule_codes
from app.application import message_queries
from app.application.direct_messages import (
    DIRECT_MESSAGE_MAXIMUM_SEQUENCE as DIRECT_MESSAGE_MAXIMUM_SEQUENCE,
)
from app.application.direct_messages import (
    open_direct_message_session as open_direct_message_session,
)
from app.application.direct_messages import (
    parse_direct_message_sequence as parse_direct_message_sequence,
)
from app.application.message_queries import (
    DIRECT_MESSAGE_PAGE_SIZE as DIRECT_MESSAGE_PAGE_SIZE,
)
from app.postgres_game_messages import (
    DIRECT_MESSAGE_INITIAL_REQUEST_SECONDS,
    DIRECT_MESSAGE_RETENTION_SECONDS,
    save_direct_message,
    set_direct_message_block,
)
from app.postgres_game_players import access_token
from app.rule_errors import RuleError, require


def prevent_direct_message_cache(current_http_response: Response):
    current_http_response.headers["Cache-Control"] = "no-store"


DIRECT_MESSAGE_API_ROUTER = APIRouter(
    prefix="/v1/direct-messages", dependencies=[Depends(prevent_direct_message_cache)]
)


class DirectMessageSendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID
    recipientId: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=1000)


class DirectMessageBlockRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    blocked: bool = Field(strict=True)


class DirectMessageAcknowledgementRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messageIds: list[str] = Field(min_length=1, max_length=100)


@DIRECT_MESSAGE_API_ROUTER.get("/request-id")
def issue_direct_message_request(current_account_session=Depends(access_token)):
    with open_direct_message_session(current_account_session) as (
        _,
        current_owner_identifier,
        current_server_timestamp,
    ):
        current_request_milliseconds = int(current_server_timestamp * 1000)
        current_request_uuid = UUID(
            int=(current_request_milliseconds << 80)
            | (7 << 76)
            | (randbits(12) << 64)
            | (2 << 62)
            | randbits(62)
        )
        return dict(
            requestId=str(current_request_uuid),
            playerId=current_owner_identifier,
            firstSendBefore=current_request_milliseconds / 1000 + DIRECT_MESSAGE_INITIAL_REQUEST_SECONDS,
            expiresAt=current_request_milliseconds / 1000 + DIRECT_MESSAGE_RETENTION_SECONDS,
        )


@DIRECT_MESSAGE_API_ROUTER.post("/messages")
def send_authenticated_direct_message(
    current_send_request: DirectMessageSendRequest, current_account_session=Depends(access_token)
):
    with open_direct_message_session(current_account_session, current_send_request.recipientId) as (
        current_database_connection,
        current_owner_identifier,
        _,
    ):
        return save_direct_message(
            current_database_connection,
            current_owner_identifier,
            current_send_request.recipientId,
            str(current_send_request.requestId),
            current_send_request.text,
        )


@DIRECT_MESSAGE_API_ROUTER.get("/conversations")
def list_direct_message_conversations(
    before: str | None = Query(default=None, max_length=19), current_account_session=Depends(access_token)
):
    current_upper_sequence = parse_direct_message_sequence(before)
    with open_direct_message_session(current_account_session) as (
        current_database_connection,
        current_owner_identifier,
        current_server_timestamp,
    ):
        return message_queries.list_direct_message_conversations(
            current_database_connection,
            current_owner_identifier,
            current_server_timestamp,
            current_upper_sequence,
        )


@DIRECT_MESSAGE_API_ROUTER.get("/conversations/{current_peer_identifier}/messages")
def read_direct_message_history(
    current_peer_identifier: str,
    before: str | None = Query(default=None, max_length=19),
    current_account_session=Depends(access_token),
):
    current_upper_sequence = parse_direct_message_sequence(before)
    with open_direct_message_session(current_account_session, current_peer_identifier) as (
        current_database_connection,
        current_owner_identifier,
        current_server_timestamp,
    ):
        return message_queries.read_direct_message_history(
            current_database_connection,
            current_owner_identifier,
            current_server_timestamp,
            current_peer_identifier,
            current_upper_sequence,
        )


@DIRECT_MESSAGE_API_ROUTER.put("/blocks/{current_peer_identifier}")
def update_direct_message_block(
    current_peer_identifier: str,
    current_block_request: DirectMessageBlockRequest,
    current_account_session=Depends(access_token),
):
    with open_direct_message_session(current_account_session, current_peer_identifier) as (
        current_database_connection,
        current_owner_identifier,
        _,
    ):
        set_direct_message_block(
            current_database_connection,
            current_owner_identifier,
            current_peer_identifier,
            current_block_request.blocked,
        )
        return dict(playerId=current_peer_identifier, blocked=current_block_request.blocked)


@DIRECT_MESSAGE_API_ROUTER.get("/blocks")
def list_direct_message_blocks(
    after: str | None = Query(default=None, max_length=200), current_account_session=Depends(access_token)
):
    with open_direct_message_session(current_account_session) as (
        current_database_connection,
        current_owner_identifier,
        _,
    ):
        return message_queries.list_direct_message_blocks(
            current_database_connection, current_owner_identifier, after
        )


@DIRECT_MESSAGE_API_ROUTER.get("/notifications")
def read_direct_message_notifications(current_account_session=Depends(access_token)):
    try:
        with open_direct_message_session(current_account_session) as (
            current_database_connection,
            current_owner_identifier,
            current_server_timestamp,
        ):
            return message_queries.read_direct_message_notifications(
                current_database_connection, current_owner_identifier, current_server_timestamp
            )
    except LockNotAvailable:
        # 조회 트랜잭션을 먼저 롤백하고 다음 알림 주기에 다시 확인한다.
        raise RuleError(rule_codes.PLAYER_BUSY, "접속 정보 갱신 중입니다. 잠시 후 다시 확인하세요.", 503) from None


@DIRECT_MESSAGE_API_ROUTER.post("/acknowledgements")
def acknowledge_direct_message_delivery(
    current_acknowledgement_request: DirectMessageAcknowledgementRequest,
    current_account_session=Depends(access_token),
):
    current_message_identifiers = [
        parse_direct_message_sequence(current_message_identifier)
        for current_message_identifier in current_acknowledgement_request.messageIds
    ]
    require(
        len(set(current_message_identifiers)) == len(current_message_identifiers),
        rule_codes.DIRECT_MESSAGE_REJECTED,
        "메시지 순번을 중복 지정할 수 없습니다.",
        422,
    )
    with open_direct_message_session(current_account_session) as (
        current_database_connection,
        current_owner_identifier,
        current_server_timestamp,
    ):
        # 만료·폐기된 메시지는 ACK로 복원하지 않는다. 다른 수신자의 메시지도 갱신하지 않는다.
        return message_queries.acknowledge_direct_message_delivery(
            current_database_connection,
            current_owner_identifier,
            current_server_timestamp,
            current_message_identifiers,
        )
