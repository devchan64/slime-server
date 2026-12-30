"""계정 소포의 발송 순번은 1부터 시작한다. 지급 대상은 발송 근거와 현재 시즌을 모두 대조한다."""
from psycopg.types.json import Jsonb

from app import rule_codes
from app.application.world_access import current_channel
from app.domain import world_channels, world_season, story_regions
from app.rule_errors import require

SCOPES = "attachment_scopes"
ATTACHMENTS = "attachments"
ORDINAL = "ordinal"
READY = "ready"
PAID = "paid"
ENDED = "ended"
WAITING = "waiting"
REVIEW = "review"
RESTRICTED = "restricted"
SCOPE = "scope"
PERMANENT = "account"
SEASONAL = "season"
WORLD = "worldId"
SEASON = "seasonId"
TARGET = "playerId"
KIND = "kind"
COSTUME = "costume"
MONEY = "money"
ITEM = "item"
COMMAND = "command"
RECEIPT = "receipt"
NUMBERS = "attachmentNumbers"
REQUEST = "requestId"


def scoped(db, row):
    """구형 발송자가 전용 캐릭터에 보낸 무근거 첨부도 일반 소포로 우회하지 않는다."""
    if row[SCOPES] is not None:
        return True
    return bool(db.execute("""SELECT 1 FROM game.story_characters WHERE player_id=%s
        AND (season_id='@world' OR season_id LIKE '@deleted:%%')""", (row["player_id"],)).fetchone())


def status(db, scope, item, player, now):
    if not isinstance(scope, dict) or TARGET not in scope:
        return REVIEW
    restricted = scope[TARGET] is not None and scope[TARGET] != player["id"]
    if scope.get(SCOPE) == PERMANENT and item[KIND] == COSTUME:
        return RESTRICTED if restricted else READY
    if (scope.get(SCOPE) != SEASONAL or item[KIND] not in (MONEY, ITEM)
            or not isinstance(scope.get(WORLD), str) or not isinstance(scope.get(SEASON), str)):
        return REVIEW
    timing = db.execute("""SELECT starts_at,ends_at FROM game.world_seasons
        WHERE world_id=%s AND season_id=%s""", (scope[WORLD], scope[SEASON])).fetchone()
    if not timing:
        return REVIEW
    if now >= timing["ends_at"]:
        return ENDED
    if now < timing["starts_at"]:
        return WAITING
    data = player["data"]
    if restricted or scope[WORLD] != data.get(world_channels.WORLD) or scope[SEASON] != data.get(world_channels.SEASON):
        return RESTRICTED
    return READY


def statuses(db, row, player, now):
    items = row[ATTACHMENTS]
    scopes = row[SCOPES] or [{} for _ in items]
    paid = {line[ORDINAL] for line in db.execute(
        "SELECT ordinal FROM game.parcel_claim_lines WHERE parcel_id=%s", (row["id"],)).fetchall()}
    data = player["data"]
    eligible = (story_regions.is_world_player(data) and current_channel(player)
                and not data.get(world_season.INHERITANCE) and world_season.active(data, now))
    result = []
    for number, (scope, item) in enumerate(zip(scopes, items, strict=True), 1):
        value = PAID if number in paid else status(db, scope, item, player, now)
        result.append(RESTRICTED if value == READY and not eligible else value)
    return result


def replay(db, owner, pid, parcel, command):
    prior = db.execute("""SELECT parcel_id,player_id,command,receipt FROM game.parcel_claims
                          WHERE owner_id=%s AND request_id=%s""", (owner, command[REQUEST])).fetchone()
    if not prior:
        return None
    require(prior["parcel_id"] == parcel and prior["player_id"] == pid and prior[COMMAND] == command,
            rule_codes.IDEMPOTENCY_CONFLICT, "기존 소포 요청과 다릅니다.")
    lines = db.execute("""SELECT ordinal FROM game.parcel_claim_lines WHERE owner_id=%s AND request_id=%s
                          ORDER BY ordinal""", (owner, command[REQUEST])).fetchall()
    receipt = prior[RECEIPT]
    require([line[ORDINAL] for line in lines] == command[NUMBERS] == receipt.get(NUMBERS)
            and receipt.get(TARGET) == pid and receipt.get(REQUEST) == command[REQUEST]
            and receipt.get("parcelId") == parcel and len(receipt[ATTACHMENTS]) == len(lines),
            rule_codes.INVALID_STATE, "소포 지급 근거를 확인하세요.")
    return receipt


def record(db, owner, pid, parcel, command, receipt):
    db.execute("""INSERT INTO game.parcel_claims(owner_id,request_id,parcel_id,player_id,command,receipt)
                  VALUES (%s,%s,%s,%s,%s,%s)""",
               (owner, command[REQUEST], parcel, pid, Jsonb(command), Jsonb(receipt)))
    db.execute("""INSERT INTO game.parcel_claim_lines(parcel_id,ordinal,owner_id,request_id)
                  SELECT %s,n,%s,%s FROM unnest(%s::integer[]) n""",
               (parcel, owner, command[REQUEST], command[NUMBERS]))
