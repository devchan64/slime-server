"""1:1 메시지 저장 경계. 호출자는 인증 후 명시적 트랜잭션을 커밋한다."""
from app import rule_codes
import hashlib
from uuid import UUID
from app.rule_errors import require

DIRECT_MESSAGE_RETENTION_SECONDS = 30 * 24 * 60 * 60
DIRECT_MESSAGE_HISTORY_LIMIT = 100
DIRECT_MESSAGE_TEXT_LIMIT = 1000
DIRECT_MESSAGE_MINUTE_LIMIT = 10
DIRECT_MESSAGE_INITIAL_REQUEST_SECONDS = 60
DIRECT_MESSAGE_CLEANUP_LIMIT = 500


def lock_direct_message_participants(current_database_connection,current_sender_identifier,current_recipient_identifier):
    if current_database_connection.autocommit:
        raise ValueError('개인 메시지는 명시적인 트랜잭션이 필요합니다.')
    require(type(current_sender_identifier) is str and type(current_recipient_identifier) is str
            and current_sender_identifier != current_recipient_identifier,rule_codes.DIRECT_MESSAGE_REJECTED,'다른 모험가를 지정하세요.',409)
    current_player_records=current_database_connection.execute(
        'SELECT * FROM game.players WHERE id=ANY(%s) ORDER BY id FOR UPDATE',
        ([current_sender_identifier,current_recipient_identifier],)).fetchall()
    require(len(current_player_records)==2 and all(current_player_record['data'].get('name') for current_player_record in current_player_records),
            rule_codes.DIRECT_MESSAGE_REJECTED,'메시지를 보낼 모험가를 찾을 수 없습니다.',404)
    return {current_player_record['id']:current_player_record for current_player_record in current_player_records}


def read_direct_message_timestamp(current_database_connection):
    return current_database_connection.execute('SELECT extract(epoch FROM clock_timestamp())::double precision AS value').fetchone()['value']


def save_direct_message(current_database_connection,current_sender_identifier,current_recipient_identifier,current_request_identifier,current_message_text):
    """인증된 호출자 전용. 동일 요청은 본문 폐기 후에도 다시 발송하지 않는다."""
    lock_direct_message_participants(current_database_connection,current_sender_identifier,current_recipient_identifier)
    current_server_timestamp=read_direct_message_timestamp(current_database_connection)
    require(type(current_message_text) is str and 1<=len(current_message_text)<=DIRECT_MESSAGE_TEXT_LIMIT and bool(current_message_text.strip()),
            rule_codes.DIRECT_MESSAGE_REJECTED,'메시지는 공백이 아닌 1~1000자로 입력하세요.',422)
    try:
        current_request_uuid=UUID(current_request_identifier)
    except (ValueError,TypeError,AttributeError):
        require(False,rule_codes.DIRECT_MESSAGE_REJECTED,'발송 요청 식별자가 올바르지 않습니다.',422)
    # UUIDv7의 발행 시각을 고정 기한으로 사용한다. ID를 바꾸는 것은 새 발송이다.
    current_request_timestamp=(current_request_uuid.int>>80)/1000
    require(current_request_uuid.version==7 and 0<=current_server_timestamp-current_request_timestamp<DIRECT_MESSAGE_RETENTION_SECONDS,
            rule_codes.DIRECT_MESSAGE_EXPIRED,'발송 요청이 만료되었거나 발행 시각이 올바르지 않습니다.',409)
    current_body_digest=hashlib.sha256(current_message_text.encode()).hexdigest()
    current_previous_request=current_database_connection.execute(
        'SELECT * FROM game.direct_message_requests WHERE sender_id=%s AND request_id=%s',
        (current_sender_identifier,current_request_uuid)).fetchone()
    if current_previous_request is not None:
        require(current_previous_request['recipient_id']==current_recipient_identifier and current_previous_request['body_digest']==current_body_digest,
                rule_codes.DIRECT_MESSAGE_CONFLICT,'같은 발송 요청의 상대나 내용이 다릅니다.',409)
        return dict(messageId=str(current_previous_request['message_id']),sentAt=current_previous_request['sent_at'])
    require(current_server_timestamp-current_request_timestamp<DIRECT_MESSAGE_INITIAL_REQUEST_SECONDS,
            rule_codes.DIRECT_MESSAGE_EXPIRED,'새 메시지는 새 발송 식별자로 보내세요.',409)
    current_block_record=current_database_connection.execute(
        'SELECT 1 FROM game.direct_message_blocks WHERE owner_id=%s AND blocked_id=%s',
        (current_recipient_identifier,current_sender_identifier)).fetchone()
    require(current_block_record is None,rule_codes.DIRECT_MESSAGE_REJECTED,'이 모험가에게 메시지를 보낼 수 없습니다.',409)
    current_recent_count=current_database_connection.execute(
        'SELECT count(*) AS total FROM game.direct_message_requests WHERE sender_id=%s AND sent_at>%s',
        (current_sender_identifier,current_server_timestamp-60)).fetchone()['total']
    require(current_recent_count<DIRECT_MESSAGE_MINUTE_LIMIT,rule_codes.DIRECT_MESSAGE_RATE_LIMIT,'1분에 새 메시지는 10개까지 보낼 수 있습니다.',429)
    current_pair_first,current_pair_second=sorted((current_sender_identifier,current_recipient_identifier))
    current_message_identifier=current_database_connection.execute('''INSERT INTO game.direct_messages
        (sender_id,recipient_id,pair_first,pair_second,body,sent_at,expires_at) VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id''',
        (current_sender_identifier,current_recipient_identifier,current_pair_first,current_pair_second,current_message_text,
         current_server_timestamp,current_server_timestamp+DIRECT_MESSAGE_RETENTION_SECONDS)).fetchone()['id']
    current_database_connection.execute('''INSERT INTO game.direct_message_requests
        (sender_id,request_id,recipient_id,body_digest,message_id,sent_at,expires_at) VALUES (%s,%s,%s,%s,%s,%s,%s)''',
        (current_sender_identifier,current_request_uuid,current_recipient_identifier,current_body_digest,current_message_identifier,
         current_server_timestamp,current_request_timestamp+DIRECT_MESSAGE_RETENTION_SECONDS))
    current_database_connection.execute('''DELETE FROM game.direct_messages WHERE pair_first=%s AND pair_second=%s
        AND (expires_at<=%s OR id NOT IN (SELECT id FROM game.direct_messages WHERE pair_first=%s AND pair_second=%s ORDER BY id DESC LIMIT %s))''',
        (current_pair_first,current_pair_second,current_server_timestamp,current_pair_first,current_pair_second,DIRECT_MESSAGE_HISTORY_LIMIT))
    return dict(messageId=str(current_message_identifier),sentAt=current_server_timestamp)


def set_direct_message_block(current_database_connection,current_owner_identifier,current_blocked_identifier,current_block_enabled):
    lock_direct_message_participants(current_database_connection,current_owner_identifier,current_blocked_identifier)
    if type(current_block_enabled) is not bool:
        raise ValueError('수신 차단 여부는 불리언이어야 합니다.')
    if current_block_enabled:
        current_database_connection.execute('INSERT INTO game.direct_message_blocks(owner_id,blocked_id) VALUES (%s,%s) ON CONFLICT DO NOTHING',
            (current_owner_identifier,current_blocked_identifier))
    else:
        current_database_connection.execute('DELETE FROM game.direct_message_blocks WHERE owner_id=%s AND blocked_id=%s',
            (current_owner_identifier,current_blocked_identifier))


def prune_expired_direct_messages(current_database_connection):
    current_server_timestamp=read_direct_message_timestamp(current_database_connection)
    current_deleted_messages=current_database_connection.execute('''DELETE FROM game.direct_messages WHERE id IN
        (SELECT id FROM game.direct_messages WHERE expires_at<=%s ORDER BY expires_at,id LIMIT %s) RETURNING id''',
        (current_server_timestamp,DIRECT_MESSAGE_CLEANUP_LIMIT)).fetchall()
    current_deleted_requests=current_database_connection.execute('''DELETE FROM game.direct_message_requests WHERE (sender_id,request_id) IN
        (SELECT sender_id,request_id FROM game.direct_message_requests WHERE expires_at<=%s ORDER BY expires_at LIMIT %s) RETURNING request_id''',
        (current_server_timestamp,DIRECT_MESSAGE_CLEANUP_LIMIT)).fetchall()
    return dict(messages=len(current_deleted_messages),requests=len(current_deleted_requests))
