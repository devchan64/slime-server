"""지정 납품은 잠긴 전용 캐릭터의 일일 후보와 원물 배치만 사용한다."""
from datetime import date

from app.domain import raw_stock as stock, world_channels, world_guild as guild, world_season

BOARD = "deliveryBoard"
DAY = "day"
CANDIDATES = "candidates"
DAILY = "designatedDelivery"
WEEKLY = "deliveryMission"
DAYS = "deliveryDays"
GOAL = 3
MINIMUM = 2
LIMIT = 3
COSTS = {stock.INTACT: 1, stock.NORMAL: 2}


def open_board(data, now, nearby, fallback):
    """날짜가 같으면 다른 도시에서 열어도 최초 후보를 유지한다. 미달 상태도 당일 고정한다."""
    ledger = guild.current_ledger(data)
    _, day, _ = guild.weekly_window(now)
    if ledger.get(BOARD, {}).get(DAY) == day:
        return ledger[BOARD]
    pool = sorted(set(nearby))
    if len(pool) < MINIMUM:
        pool.extend(sorted(set(fallback).difference(pool)))
    if pool:
        offset = date.fromisoformat(day).toordinal() % len(pool)
        pool = pool[offset:] + pool[:offset]
    board = dict(day=day, candidates=pool[:LIMIT], openedAt=now)
    ledger[BOARD] = board
    data[guild.LEDGER] = ledger
    return board


def overview(data, owner, now, materials):
    week, day, _ = guild.weekly_window(now)
    ledger = guild.current_ledger(data)
    days = ledger.get(DAYS, {}).get(week, {})
    board = ledger.get(BOARD, {})
    current = board.get(DAY) == day
    choices = []
    if current and len(board[CANDIDATES]) >= MINIMUM:
        for key in board[CANDIDATES]:
            spec = materials.get(key, {})
            counts = {quality: sum(n for _, n in stock.delivery_rows(data, key, quality, owner)) for quality in COSTS}
            choices.append(dict(materialId=key, nameTranslations=dict(ko=spec.get("name", key),
                                en=spec.get("englishName", key)), available=counts))
    return dict(world_channels.scope(data), day=day, opened=current, choices=choices, delivered=day in days,
                completedDays=len(days), weeklyGoal=GOAL, costs=COSTS, active=world_season.active(data, now))


def submit(data, owner, now, body):
    """모든 배치를 대조한 후에만 차감한다. 지급 내역과 주간 보너스는 같은 트랜잭션에 남긴다."""
    week, day, _ = guild.weekly_window(now)
    ledger = guild.current_ledger(data)
    board = ledger.get(BOARD, {})
    days = ledger.get(DAYS, {}).get(week, {})
    key, quality = body.materialId, body.preservation
    if (not world_season.active(data, now) or body.worldId != data[world_channels.WORLD]
            or body.worldSeasonId != data[world_channels.SEASON] or body.day != day
            or board.get(DAY) != day or len(board[CANDIDATES]) < MINIMUM or key not in board[CANDIDATES]
            or day in days or quality not in COSTS):
        return 0
    remaining = COSTS[quality]
    plan = []
    for row, available in stock.delivery_rows(data, key, quality, owner):
        count = min(remaining, available)
        plan.append((row, count))
        remaining -= count
        if not remaining:
            break
    if remaining:
        return 0
    sources = []
    for row, count in plan:
        sources.append(dict(batchId=row[stock.BATCH_ID], battleId=row[stock.SOURCE_ID],
                            itemSequences=row[stock.SEQUENCES][-count:]))
        stock.consume_selected(data, key, count, batch_id=row[stock.BATCH_ID],
                               version=row[stock.VERSION], source=stock.BATTLE)
    days[day] = dict(requestId=str(body.requestId), materialId=key, preservation=quality, sources=sources,
                     quantity=COSTS[quality], earnedAt=now)
    ledger.setdefault(DAYS, {})[week] = days
    awards = ledger[guild.AWARDS]
    awards[f"{DAILY}:{day}"] = dict(activity=DAILY, sourceId=day, points=1, earnedAt=now)
    if len(days) == GOAL:
        awards[f"{WEEKLY}:{week}"] = dict(activity=WEEKLY, sourceId=week, points=3, earnedAt=now)
        return 4
    return 1
