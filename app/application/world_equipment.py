"""전용 캐릭터의 시즌별 지급 장비는 제작 목록과 분리한다."""
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.domain import game_states, world_channels
from app.domain.battle_stats import CATEGORY, MAIN_HAND
from app.domain.equipment_slots import ITEM_SLOT
from app.domain.player import VERSION
from app.item_catalog import WORLD_STARTER, catalog
from app.postgres_game_inventory import ORIGIN_CONTRACT, history

STAFF = "training-staff"
KIND = "staff"
PREFIX = "starter-world:"
DURABILITY = "maxDurability"
BONUS = "statBonus"
CRAFT = "craft"
PRICE = "referencePriceP"


def definition():
    rules = catalog()
    group = rules.get(WORLD_STARTER)
    spec = group.get(STAFF) if isinstance(group, dict) else None
    if not isinstance(spec, dict) or STAFF in rules[CRAFT]:
        return None
    if spec.get(ITEM_SLOT) != MAIN_HAND or spec.get(CATEGORY) != KIND or spec.get(PRICE) != 0:
        return None
    if not all(isinstance(spec.get(k), str) and spec[k].strip() for k in ("name", "englishName", "description")):
        return None
    if not all(type(spec.get(k)) is int and spec[k] > 0 for k in (VERSION, "weightG", DURABILITY)):
        return None
    bonus = spec.get(BONUS)
    if isinstance(bonus, dict) and all(type(bonus.get(k)) is int for k in ("attackFlat", "defenseFlat")):
        return spec
    return None


def source(pid, data):
    return f"{PREFIX}{data[world_channels.WORLD]}:{data[world_channels.SEASON]}:{pid}"


def untouched(items, pid, old):
    """지급 도입 전의 빈 가방과 미입장 시즌의 자동 지급품만 허용한다."""
    if not items:
        return True
    item = items[0]
    return (len(items) == 1 and item["definition_id"] == STAFF and not item["equipped_slot"]
            and not item["transferred"] and item[ORIGIN_CONTRACT] == source(pid, old))


def grant(db, pid, data, now, spec):
    """생성 또는 전환 트랜잭션 안에서만 호출한다. 지급 출처가 충돌하면 전체를 취소한다."""
    origin = source(pid, data)
    durability = spec[DURABILITY]
    item = db.execute(
        """INSERT INTO game.equipment_instances
           (id,owner_player_id,definition_id,definition_version,definition_snapshot,
            current_durability,max_durability,created_at,origin_contract_id)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (str(uuid4()), pid, STAFF, spec[VERSION], Jsonb(spec), durability, durability, now, origin),
    ).fetchone()
    history(db, item, game_states.ITEM_ACQUIRED, origin, now)
