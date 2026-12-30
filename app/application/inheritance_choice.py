"""승계 확정은 계정·명단·장비 잠금 아래에서 같은 개체를 가방으로 되돌리는 일회성 명령이다."""
from psycopg.types.json import Jsonb

from app import rule_codes
from app.application import season_equipment
from app.application.world_access import require_current_world
from app.channel_jobs import database_time
from app.costume_policy import policy
from app.domain import world_channels, world_season
from app.domain.player import VERSION, advance_version
from app.repositories.players import save_progress
from app.rule_errors import require, RuleError

PATH = "/v1/world/inheritance"
SNAPSHOT = "definition_snapshot"
DURABILITY = "current_durability"
ITEM_VERSION = "definition_version"
DEFINITION = "definition_id"
RECEIPT = "receipt"
COMMAND = "command"
PENDING = "settlementPending"
EXCESS_G = "excessWeightG"
EXCESS_COUNT = "excessItems"
FITS = "fitsBag"
WEIGHT = "selectedWeightG"
PREPARED = "preparedAt"


def restore(db, player, item, now):
    data = player["data"]
    pending = data[world_season.INHERITANCE]
    restored = db.execute("""
        UPDATE game.equipment_instances SET retired_at=NULL,state_version=state_version+1
        WHERE id=%s AND owner_player_id=%s AND retired_at=%s AND equipped_slot IS NULL
          AND reservation_id IS NULL AND state_version=%s AND definition_snapshot=%s
          AND current_durability=%s AND max_durability=%s AND definition_id=%s AND definition_version=%s
        RETURNING id""", (item["id"],player["id"],pending[PREPARED],item["state_version"]+1,
                          Jsonb(item[SNAPSHOT]),item[DURABILITY],item["max_durability"],
                          item[DEFINITION],item[ITEM_VERSION])).fetchone()
    require(restored, rule_codes.STATE_CHANGED, "승계 장비의 상태가 변경되었습니다.")
    db.execute("""INSERT INTO game.world_equipment_transfers
                  (instance_id,world_id,source_season_id,target_season_id,player_id,transferred_at)
                  VALUES (%s,%s,%s,%s,%s,%s)""",
               (item["id"],data[world_channels.WORLD],pending[world_season.SOURCE],
                data[world_channels.SEASON],player["id"],now))


def confirm(db, owner, player, body):
    data = player["data"]
    command = body.model_dump(mode="json")
    prior = db.execute("""SELECT player_id,command,receipt FROM game.world_inheritance_choices
                          WHERE owner_id=%s AND request_id=%s""", (owner,body.requestId)).fetchone()
    if prior:
        require(prior["player_id"] == player["id"] and prior[COMMAND] == command,
                rule_codes.IDEMPOTENCY_CONFLICT, "요청 내용이 이전 승계 기록과 다릅니다.")
        return prior[RECEIPT]
    require_current_world(player)
    pending = data.get(world_season.INHERITANCE)
    require(pending and pending[world_season.SOURCE] == body.sourceSeasonId
            and data[world_channels.SEASON] == body.targetSeasonId and data[VERSION] == body.expectedVersion
            and player["id"] == body.characterId and not player["active"],
            rule_codes.STATE_CHANGED, "캐릭터와 승계 대상 시즌을 확인하세요.")
    selected = body.instanceIds
    require(body.skip == (not selected), rule_codes.INVALID_EQUIPMENT, "승계 없이 시작할지 확인하세요.")
    db.execute("""SELECT id FROM game.equipment_instances WHERE owner_player_id=%s AND id=ANY(%s)
                  ORDER BY id FOR UPDATE""", (player["id"],selected)).fetchall()
    now = database_time(db)
    require(world_season.active(data, now) and world_season.schedule(data)==world_season.schedule(policy()[0]),
            rule_codes.WORLD_SEASON_CLOSED, "승계 대상 시즌이 종료되었습니다.")
    try:
        result = season_equipment.preview(db, player, selected)
    except ValueError as exc:
        raise RuleError(rule_codes.INVALID_EQUIPMENT, "승계 후보를 확인하세요.") from exc
    require(not result[PENDING] and not result[season_equipment.UNDER_REVIEW]
            and not result[EXCESS_G] and not result[EXCESS_COUNT] and result[FITS],
            rule_codes.INVALID_EQUIPMENT, "사용 근거와 무게·개수·가방 한도를 확인하세요.")
    items = season_equipment.frozen_items(db, player)
    for iid in selected:
        restore(db, player, items[iid], now)
    receipt = dict(instanceIds=selected, confirmedAt=now, targetSeasonId=body.targetSeasonId,
                   sourceSeasonId=body.sourceSeasonId, characterId=player["id"], weightG=result[WEIGHT])
    db.execute("""INSERT INTO game.world_inheritance_choices
                  (world_id,target_season_id,owner_id,player_id,request_id,command,receipt)
                  VALUES (%s,%s,%s,%s,%s,%s,%s)""",
               (data[world_channels.WORLD],body.targetSeasonId,owner,player["id"],body.requestId,
                Jsonb(command),Jsonb(receipt)))
    del data[world_season.INHERITANCE]
    advance_version(data)
    save_progress(db, player["id"], data)
    return receipt
