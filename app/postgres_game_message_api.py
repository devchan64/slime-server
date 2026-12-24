"""인증된 모험가만 사용하는 개인 메시지 HTTP 경계. 공개 상태에는 본문을 넣지 않는다."""
from contextlib import contextmanager
from secrets import randbits
from uuid import UUID
from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from app.db import connect
from app.rule_errors import require
from app.postgres_game_players import access_token, lock_session, selected_roster
from app.postgres_game_messages import (lock_direct_message_participants, read_direct_message_timestamp,
    save_direct_message, set_direct_message_block, DIRECT_MESSAGE_RETENTION_SECONDS, DIRECT_MESSAGE_INITIAL_REQUEST_SECONDS)

DIRECT_MESSAGE_PAGE_SIZE = 50
DIRECT_MESSAGE_MAXIMUM_SEQUENCE = 9223372036854775807


def prevent_direct_message_cache(current_http_response: Response):
    current_http_response.headers['Cache-Control']='no-store'


DIRECT_MESSAGE_API_ROUTER=APIRouter(prefix='/v1/direct-messages',dependencies=[Depends(prevent_direct_message_cache)])


class DirectMessageSendRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    requestId: UUID
    recipientId: str=Field(min_length=1,max_length=200)
    text: str=Field(min_length=1,max_length=1000)


class DirectMessageBlockRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    blocked: bool=Field(strict=True)


class DirectMessageAcknowledgementRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    messageIds: list[str]=Field(min_length=1,max_length=100)


@contextmanager
def open_direct_message_session(token, peer=None):
    with connect() as db:
        session = lock_session(db, token)
        owner = session["user_id"]
        # 서로 동시에 전송할 때도 두 플레이어를 동일한 순서로 잠근다.
        if peer is not None:
            selected = db.execute("SELECT player_id FROM game.story_characters WHERE owner_id=%s AND selected",
                                  (owner,)).fetchone()
            sender = selected["player_id"] if selected else owner
            lock_direct_message_participants(db, sender, peer)
        _, player, _ = selected_roster(db, session)
        require(not player["active"] and (peer is None or sender == player["id"]),
                "INVALID_STATE", "현재 캐릭터와 접속 상태를 확인하세요.")
        yield db, player["id"], read_direct_message_timestamp(db)


def parse_direct_message_sequence(current_cursor_value):
    if current_cursor_value is None:
        return DIRECT_MESSAGE_MAXIMUM_SEQUENCE
    require(type(current_cursor_value) is str and current_cursor_value.isascii() and current_cursor_value.isdecimal()
            and 1<=len(current_cursor_value)<=19 and 0<int(current_cursor_value)<=DIRECT_MESSAGE_MAXIMUM_SEQUENCE,
            'DIRECT_MESSAGE_REJECTED','메시지 순번이 올바르지 않습니다.',422)
    return int(current_cursor_value)


@DIRECT_MESSAGE_API_ROUTER.get('/request-id')
def issue_direct_message_request(current_account_session=Depends(access_token)):
    with open_direct_message_session(current_account_session) as (_,current_owner_identifier,current_server_timestamp):
        current_request_milliseconds=int(current_server_timestamp*1000)
        current_request_uuid=UUID(int=(current_request_milliseconds<<80)|(7<<76)|(randbits(12)<<64)|(2<<62)|randbits(62))
        return dict(requestId=str(current_request_uuid),playerId=current_owner_identifier,
            firstSendBefore=current_request_milliseconds/1000+DIRECT_MESSAGE_INITIAL_REQUEST_SECONDS,
            expiresAt=current_request_milliseconds/1000+DIRECT_MESSAGE_RETENTION_SECONDS)


@DIRECT_MESSAGE_API_ROUTER.post('/messages')
def send_authenticated_direct_message(current_send_request:DirectMessageSendRequest,current_account_session=Depends(access_token)):
    with open_direct_message_session(current_account_session,current_send_request.recipientId) as (current_database_connection,current_owner_identifier,_):
        return save_direct_message(current_database_connection,current_owner_identifier,current_send_request.recipientId,
            str(current_send_request.requestId),current_send_request.text)


@DIRECT_MESSAGE_API_ROUTER.get('/conversations')
def list_direct_message_conversations(before:str|None=Query(default=None,max_length=19),current_account_session=Depends(access_token)):
    current_upper_sequence=parse_direct_message_sequence(before)
    with open_direct_message_session(current_account_session) as (current_database_connection,current_owner_identifier,current_server_timestamp):
        current_conversation_rows=current_database_connection.execute('''WITH latest AS (
            SELECT DISTINCT ON (pair_first,pair_second) id,sender_id,recipient_id,sent_at
            FROM game.direct_messages WHERE (sender_id=%s OR recipient_id=%s) AND expires_at>%s
            ORDER BY pair_first,pair_second,id DESC)
            SELECT latest.*,peer.id AS peer_id,peer.data->>'name' AS peer_name FROM latest
            JOIN game.players peer ON peer.id=CASE WHEN latest.sender_id=%s THEN latest.recipient_id ELSE latest.sender_id END
            WHERE latest.id<%s ORDER BY latest.id DESC LIMIT %s''',
            (current_owner_identifier,current_owner_identifier,current_server_timestamp,current_owner_identifier,current_upper_sequence,DIRECT_MESSAGE_PAGE_SIZE+1)).fetchall()
        current_page_rows=current_conversation_rows[:DIRECT_MESSAGE_PAGE_SIZE]
        return dict(serverTime=current_server_timestamp,entries=[dict(playerId=current_conversation_row['peer_id'],
            name=current_conversation_row['peer_name'],latestMessageId=str(current_conversation_row['id']),sentAt=current_conversation_row['sent_at'])
            for current_conversation_row in current_page_rows],
            nextCursor=str(current_page_rows[-1]['id']) if len(current_conversation_rows)>DIRECT_MESSAGE_PAGE_SIZE else None)


@DIRECT_MESSAGE_API_ROUTER.get('/conversations/{current_peer_identifier}/messages')
def read_direct_message_history(current_peer_identifier:str,before:str|None=Query(default=None,max_length=19),current_account_session=Depends(access_token)):
    current_upper_sequence=parse_direct_message_sequence(before)
    with open_direct_message_session(current_account_session,current_peer_identifier) as (current_database_connection,current_owner_identifier,current_server_timestamp):
        current_pair_first,current_pair_second=sorted((current_owner_identifier,current_peer_identifier))
        current_message_rows=current_database_connection.execute('''SELECT id,sender_id,recipient_id,body,sent_at,expires_at
            FROM game.direct_messages WHERE pair_first=%s AND pair_second=%s AND expires_at>%s AND id<%s ORDER BY id DESC LIMIT %s''',
            (current_pair_first,current_pair_second,current_server_timestamp,current_upper_sequence,DIRECT_MESSAGE_PAGE_SIZE+1)).fetchall()
        current_peer_record=current_database_connection.execute("SELECT data->>'name' AS name FROM game.players WHERE id=%s",(current_peer_identifier,)).fetchone()
        current_block_record=current_database_connection.execute('SELECT 1 FROM game.direct_message_blocks WHERE owner_id=%s AND blocked_id=%s',
            (current_owner_identifier,current_peer_identifier)).fetchone()
        current_page_rows=current_message_rows[:DIRECT_MESSAGE_PAGE_SIZE]
        return dict(serverTime=current_server_timestamp,peer=dict(playerId=current_peer_identifier,name=current_peer_record['name']),blocked=current_block_record is not None,
            entries=[dict(messageId=str(current_message_row['id']),senderId=current_message_row['sender_id'],recipientId=current_message_row['recipient_id'],
                text=current_message_row['body'],sentAt=current_message_row['sent_at'],expiresAt=current_message_row['expires_at']) for current_message_row in reversed(current_page_rows)],
            nextCursor=str(current_page_rows[-1]['id']) if len(current_message_rows)>DIRECT_MESSAGE_PAGE_SIZE else None)


@DIRECT_MESSAGE_API_ROUTER.put('/blocks/{current_peer_identifier}')
def update_direct_message_block(current_peer_identifier:str,current_block_request:DirectMessageBlockRequest,current_account_session=Depends(access_token)):
    with open_direct_message_session(current_account_session,current_peer_identifier) as (current_database_connection,current_owner_identifier,_):
        set_direct_message_block(current_database_connection,current_owner_identifier,current_peer_identifier,current_block_request.blocked)
        return dict(playerId=current_peer_identifier,blocked=current_block_request.blocked)


@DIRECT_MESSAGE_API_ROUTER.get('/blocks')
def list_direct_message_blocks(after:str|None=Query(default=None,max_length=200),current_account_session=Depends(access_token)):
    with open_direct_message_session(current_account_session) as (current_database_connection,current_owner_identifier,_):
        current_block_rows=current_database_connection.execute('''SELECT blocked_id,players.data->>'name' AS name
            FROM game.direct_message_blocks JOIN game.players players ON players.id=blocked_id
            WHERE owner_id=%s AND blocked_id>%s ORDER BY blocked_id LIMIT %s''',
            (current_owner_identifier,after or '',DIRECT_MESSAGE_PAGE_SIZE+1)).fetchall()
        current_page_rows=current_block_rows[:DIRECT_MESSAGE_PAGE_SIZE]
        return dict(entries=[dict(playerId=current_block_row['blocked_id'],name=current_block_row['name']) for current_block_row in current_page_rows],
            nextCursor=current_page_rows[-1]['blocked_id'] if len(current_block_rows)>DIRECT_MESSAGE_PAGE_SIZE else None)


@DIRECT_MESSAGE_API_ROUTER.get('/notifications')
def read_direct_message_notifications(current_account_session=Depends(access_token)):
    with open_direct_message_session(current_account_session) as (current_database_connection,current_owner_identifier,current_server_timestamp):
        current_notice_record=current_database_connection.execute('''SELECT count(*) AS total,max(id) AS latest FROM game.direct_messages
            WHERE recipient_id=%s AND acknowledged_at IS NULL AND expires_at>%s''',(current_owner_identifier,current_server_timestamp)).fetchone()
        return dict(serverTime=current_server_timestamp,count=current_notice_record['total'],
            latestMessageId=str(current_notice_record['latest']) if current_notice_record['latest'] is not None else None)


@DIRECT_MESSAGE_API_ROUTER.post('/acknowledgements')
def acknowledge_direct_message_delivery(current_acknowledgement_request:DirectMessageAcknowledgementRequest,current_account_session=Depends(access_token)):
    current_message_identifiers=[parse_direct_message_sequence(current_message_identifier) for current_message_identifier in current_acknowledgement_request.messageIds]
    require(len(set(current_message_identifiers))==len(current_message_identifiers),'DIRECT_MESSAGE_REJECTED','메시지 순번을 중복 지정할 수 없습니다.',422)
    with open_direct_message_session(current_account_session) as (current_database_connection,current_owner_identifier,current_server_timestamp):
        # 만료·폐기된 메시지는 ACK로 복원하지 않는다. 다른 수신자의 메시지도 갱신하지 않는다.
        current_updated_rows=current_database_connection.execute('''UPDATE game.direct_messages SET acknowledged_at=COALESCE(acknowledged_at,%s)
            WHERE recipient_id=%s AND id=ANY(%s) AND expires_at>%s RETURNING id''',
            (current_server_timestamp,current_owner_identifier,current_message_identifiers,current_server_timestamp)).fetchall()
        return dict(messageIds=[str(current_message_identifier) for current_message_identifier in sorted(current_updated_row['id'] for current_updated_row in current_updated_rows)])
