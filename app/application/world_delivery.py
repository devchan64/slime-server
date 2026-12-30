"""길드에서 일일 후보를 확정하고 이후 납품은 저장된 후보와만 대조한다."""
import logging

from slime_engine.layout import CONNECTIONS, TARGET
from app import rule_codes, world_commands
from app.application import guild
from app.application.world_access import require_current_world
from app.domain import world_delivery as delivery, world_hunt_fields as hunt
from app.domain.battle_lighting import MOSS_CLEARING
from app.domain.encounter_arenas import GUARDIAN
from app.domain.field_encounter import FIELD_SLOTS
from app.field_monster_view import ENCOUNTER, SPECIES_ID
from app.postgres_game_inventory import catalog
from app.repositories import season_goals
from app.rule_errors import require
from app.story_world import WORLD

MATERIAL_ID = "materialId"
STARTER = ("moss-shell", "protein-jelly")
logger = logging.getLogger(__name__)


def ordinary_materials(field, materials):
    """상시 일반 조우의 기본 드롭 표에서 실제 원물로 등록된 품목만 사용한다."""
    species = {slot[ENCOUNTER][SPECIES_ID] for mid, slot in field.get(FIELD_SLOTS, {}).items() if mid != GUARDIAN}
    return {item[MATERIAL_ID] for kind in species
            for item in field.get(hunt.DROPS, {}).get(kind, {}).get(hunt.MATERIALS, ())
            if item.get(hunt.CHANCE, 0) > 0 and item[MATERIAL_ID] in materials}


def command(db, player, fields, body, now, kind):
    require_current_world(player)
    city = guild.city_for(db, fields, player, body.facilityId, now)
    data = player["data"]
    if kind == world_commands.DELIVERY_OPEN:
        materials = catalog()[hunt.MATERIALS]
        nearby = set()
        for link in fields[city].get(WORLD, {}).get(CONNECTIONS, ()):
            nearby.update(ordinary_materials(fields.get(link[TARGET], {}), materials))
        fallback = ordinary_materials(fields.get(MOSS_CLEARING, {}), materials).intersection(STARTER)
        board = delivery.open_board(data, now, nearby, fallback)
        if len(board[delivery.CANDIDATES]) < delivery.MINIMUM:
            logger.warning("지정 납품 일반 원물 부족 city=%s day=%s missing=%s", city, board[delivery.DAY],
                           sorted(set(STARTER).difference(board[delivery.CANDIDATES])))
        return None
    earned = delivery.submit(data, player["id"], now, body)
    require(earned, rule_codes.INVALID_STATE, "납품 날짜·시즌·품목과 원물 잔량을 다시 확인하세요.")
    season_goals.record_guild_threshold(db, player, earned, now)
    return dict(deliveryReceipt=dict(day=body.day, materialId=body.materialId, preservation=body.preservation,
                                     quantity=delivery.COSTS[body.preservation], guildPointsEarned=earned))
