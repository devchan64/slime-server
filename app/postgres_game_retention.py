"""수신 스트림의 만료된 연속 prefix만 동일 세션 잠금 아래 정리한다."""

RETENTION_SECONDS = 600
CLEANUP_PLAYER_LIMIT = 64


def prune_events(connection, now):
    cutoff = now - RETENTION_SECONDS
    # 시계 역행으로 최근 이벤트 뒤에 오래된 시각이 있어도 중간을 삭제하지 않는다.
    players = connection.execute('''
        SELECT p.id FROM game.players p WHERE EXISTS (
          SELECT 1 FROM game.events e WHERE e.player=p.id AND e.created<%s
          AND NOT EXISTS (SELECT 1 FROM game.events earlier
            WHERE earlier.player=e.player AND earlier.epoch=e.epoch
              AND earlier.seq<e.seq AND earlier.created>=%s))
        ORDER BY p.id LIMIT %s FOR UPDATE OF p SKIP LOCKED
    ''', (cutoff, cutoff, CLEANUP_PLAYER_LIMIT)).fetchall()
    deleted = 0
    for player in players:
        rows = connection.execute('''
            WITH removed AS (
              DELETE FROM game.events e WHERE e.player=%s AND e.created<%s
              AND NOT EXISTS (SELECT 1 FROM game.events earlier
                WHERE earlier.player=e.player AND earlier.epoch=e.epoch
                  AND earlier.seq<e.seq AND earlier.created>=%s)
              RETURNING epoch, seq)
            SELECT epoch, max(seq)+1 AS minimum, count(*) AS count
            FROM removed GROUP BY epoch
        ''', (player['id'], cutoff, cutoff)).fetchall()
        for row in rows:
            connection.execute('''
                INSERT INTO game.event_retention(player,epoch,min_retained_sequence)
                VALUES (%s,%s,%s) ON CONFLICT(player,epoch) DO UPDATE SET
                  min_retained_sequence=GREATEST(game.event_retention.min_retained_sequence,
                                                EXCLUDED.min_retained_sequence)
            ''', (player['id'], row['epoch'], row['minimum']))
            deleted += row['count']
        # 회수된 epoch는 replay 대상이 아니며 남은 이벤트도 없으면 경계 기록을 지운다.
        connection.execute('''DELETE FROM game.event_retention r USING game.players p
            WHERE r.player=%s AND p.id=r.player AND r.epoch<>p.epoch
              AND NOT EXISTS (SELECT 1 FROM game.events e WHERE e.player=r.player AND e.epoch=r.epoch)
        ''', (player['id'],))
    return deleted
