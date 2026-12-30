"""선택 기간을 계산할 때 준비 원본과 마지막 장애의 복구 시각을 함께 읽는다."""
from app.domain import world_channels, world_season

RESTORED = "restored_at"
STARTED = "started_at"


def effective_window(db, pid, data):
    """열린 장애는 None으로 보류한다. 전환 이후 복구되면 다음 시즌에서 7일을 계산한다."""
    pending = data[world_season.INHERITANCE]
    outage = db.execute("""
        SELECT started_at,restored_at FROM game.world_choice_outages
        WHERE world_id=%s AND target_season_id=%s AND player_id=%s
        ORDER BY started_at DESC,restored_at DESC NULLS FIRST LIMIT 1""",
        (data[world_channels.WORLD], data[world_channels.SEASON], pid)).fetchone()
    if outage and outage[RESTORED] is None:
        return None
    review = db.execute("""
        SELECT resolved_at FROM game.world_equipment_reviews
        WHERE world_id=%s AND season_id=%s AND target_season_id=%s AND player_id=%s""",
        (data[world_channels.WORLD],pending[world_season.SOURCE],data[world_channels.SEASON],pid)).fetchone()
    if not outage and not review:
        return pending
    restored = max(outage[RESTORED] if outage else 0, review["resolved_at"] if review else 0)
    end = world_season.schedule(data)["endsAt"]
    original = pending.get(world_season.DEADLINE, max(end, pending[world_season.PREPARED]+world_season.MINIMUM_CHOICE_TIME))
    deadline = max(original, min(end, restored) + world_season.MINIMUM_CHOICE_TIME)
    return {**pending, world_season.DEADLINE: deadline,
            world_season.RECOVERY: pending.get(world_season.RECOVERY, False) or deadline > original}
