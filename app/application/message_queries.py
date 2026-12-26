"""개인 대화와 수신 내역 조회·확인. 연결과 커밋은 호출자가 관리한다."""

DIRECT_MESSAGE_PAGE_SIZE = 50


def list_direct_message_conversations(
    current_database_connection, current_owner_identifier, current_server_timestamp, current_upper_sequence
):
    current_conversation_rows = current_database_connection.execute(
        """WITH latest AS (
        SELECT DISTINCT ON (pair_first,pair_second) id,sender_id,recipient_id,sent_at
        FROM game.direct_messages WHERE (sender_id=%s OR recipient_id=%s) AND expires_at>%s
        ORDER BY pair_first,pair_second,id DESC)
        SELECT latest.*,peer.id AS peer_id,peer.data->>'name' AS peer_name FROM latest
        JOIN game.players peer ON peer.id=CASE WHEN latest.sender_id=%s THEN latest.recipient_id ELSE latest.sender_id END
        WHERE latest.id<%s ORDER BY latest.id DESC LIMIT %s""",
        (
            current_owner_identifier,
            current_owner_identifier,
            current_server_timestamp,
            current_owner_identifier,
            current_upper_sequence,
            DIRECT_MESSAGE_PAGE_SIZE + 1,
        ),
    ).fetchall()
    current_page_rows = current_conversation_rows[:DIRECT_MESSAGE_PAGE_SIZE]
    return dict(
        serverTime=current_server_timestamp,
        entries=[
            dict(
                playerId=current_conversation_row["peer_id"],
                name=current_conversation_row["peer_name"],
                latestMessageId=str(current_conversation_row["id"]),
                sentAt=current_conversation_row["sent_at"],
            )
            for current_conversation_row in current_page_rows
        ],
        nextCursor=str(current_page_rows[-1]["id"])
        if len(current_conversation_rows) > DIRECT_MESSAGE_PAGE_SIZE
        else None,
    )


def read_direct_message_history(
    current_database_connection,
    current_owner_identifier,
    current_server_timestamp,
    current_peer_identifier,
    current_upper_sequence,
):
    current_pair_first, current_pair_second = sorted((current_owner_identifier, current_peer_identifier))
    current_message_rows = current_database_connection.execute(
        """SELECT id,sender_id,recipient_id,body,sent_at,expires_at
        FROM game.direct_messages WHERE pair_first=%s AND pair_second=%s AND expires_at>%s AND id<%s ORDER BY id DESC LIMIT %s""",
        (
            current_pair_first,
            current_pair_second,
            current_server_timestamp,
            current_upper_sequence,
            DIRECT_MESSAGE_PAGE_SIZE + 1,
        ),
    ).fetchall()
    current_peer_record = current_database_connection.execute(
        "SELECT data->>'name' AS name FROM game.players WHERE id=%s", (current_peer_identifier,)
    ).fetchone()
    current_block_record = current_database_connection.execute(
        "SELECT 1 FROM game.direct_message_blocks WHERE owner_id=%s AND blocked_id=%s",
        (current_owner_identifier, current_peer_identifier),
    ).fetchone()
    current_page_rows = current_message_rows[:DIRECT_MESSAGE_PAGE_SIZE]
    return dict(
        serverTime=current_server_timestamp,
        peer=dict(playerId=current_peer_identifier, name=current_peer_record["name"]),
        blocked=current_block_record is not None,
        entries=[
            dict(
                messageId=str(current_message_row["id"]),
                senderId=current_message_row["sender_id"],
                recipientId=current_message_row["recipient_id"],
                text=current_message_row["body"],
                sentAt=current_message_row["sent_at"],
                expiresAt=current_message_row["expires_at"],
            )
            for current_message_row in reversed(current_page_rows)
        ],
        nextCursor=str(current_page_rows[-1]["id"])
        if len(current_message_rows) > DIRECT_MESSAGE_PAGE_SIZE
        else None,
    )


def list_direct_message_blocks(current_database_connection, current_owner_identifier, after):
    current_block_rows = current_database_connection.execute(
        """SELECT blocked_id,players.data->>'name' AS name
        FROM game.direct_message_blocks JOIN game.players players ON players.id=blocked_id
        WHERE owner_id=%s AND blocked_id>%s ORDER BY blocked_id LIMIT %s""",
        (current_owner_identifier, after or "", DIRECT_MESSAGE_PAGE_SIZE + 1),
    ).fetchall()
    current_page_rows = current_block_rows[:DIRECT_MESSAGE_PAGE_SIZE]
    return dict(
        entries=[
            dict(playerId=current_block_row["blocked_id"], name=current_block_row["name"])
            for current_block_row in current_page_rows
        ],
        nextCursor=current_page_rows[-1]["blocked_id"]
        if len(current_block_rows) > DIRECT_MESSAGE_PAGE_SIZE
        else None,
    )


def read_direct_message_notifications(
    current_database_connection, current_owner_identifier, current_server_timestamp
):
    current_notice_record = current_database_connection.execute(
        """SELECT count(*) AS total,max(id) AS latest FROM game.direct_messages
        WHERE recipient_id=%s AND acknowledged_at IS NULL AND expires_at>%s""",
        (current_owner_identifier, current_server_timestamp),
    ).fetchone()
    return dict(
        serverTime=current_server_timestamp,
        count=current_notice_record["total"],
        latestMessageId=str(current_notice_record["latest"])
        if current_notice_record["latest"] is not None
        else None,
    )


def acknowledge_direct_message_delivery(
    current_database_connection,
    current_owner_identifier,
    current_server_timestamp,
    current_message_identifiers,
):
    current_updated_rows = current_database_connection.execute(
        """UPDATE game.direct_messages SET acknowledged_at=COALESCE(acknowledged_at,%s)
        WHERE recipient_id=%s AND id=ANY(%s) AND expires_at>%s RETURNING id""",
        (
            current_server_timestamp,
            current_owner_identifier,
            current_message_identifiers,
            current_server_timestamp,
        ),
    ).fetchall()
    return dict(
        messageIds=[
            str(current_message_identifier)
            for current_message_identifier in sorted(
                current_updated_row["id"] for current_updated_row in current_updated_rows
            )
        ]
    )
