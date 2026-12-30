"""전용 캐릭터의 시즌별 지급 장비는 제작 목록과 분리한다."""
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.application import season_equipment as equipment
from app.domain import game_states, world_channels
from app.domain.battle_stats import CATEGORY, MAIN_HAND
from app.domain.equipment_slots import ITEM_SLOT
from app.domain.player import VERSION
from app.item_catalog import TRACE_STARTER, WORLD_STARTER, catalog
from app.postgres_game_inventory import ORIGIN_CONTRACT, history

STAFF = "training-staff"
KIND = "staff"
PREFIX = "starter-world:"
DURABILITY = "maxDurability"
BONUS = "statBonus"
CRAFT = "craft"
PRICE = "referencePriceP"
MAXIMUM = "max_durability"
INITIAL_VERSION = 1


def checked_staff(rules):
    """등록 검사와 실제 지급이 같은 기준을 사용한다. 잘못된 항목은 검수자에게만 알린다."""
    group = rules.get(WORLD_STARTER)
    spec = group.get(STAFF) if isinstance(group, dict) else None
    if not isinstance(spec, dict):
        raise ValueError(f"{WORLD_STARTER}.{STAFF} 지급 정의가 없습니다.")
    if STAFF in rules[CRAFT] or STAFF in rules.get(TRACE_STARTER, {}):
        raise ValueError("지급 장비 ID가 제작품 또는 스토리 장비와 중복됩니다.")
    if spec.get(ITEM_SLOT) != MAIN_HAND or spec.get(CATEGORY) != KIND:
        raise ValueError("주무기 슬롯과 스태프 분류를 확인하세요.")
    if type(spec.get(PRICE)) is not int or spec[PRICE] != 0:
        raise ValueError(f"{PRICE} 값은 정수 0이어야 합니다.")
    for key in ("name", "englishName", "description"):
        if not isinstance(spec.get(key), str) or not spec[key].strip():
            raise ValueError(f"{key} 문구가 필요합니다.")
    for key in (VERSION, "weightG", DURABILITY):
        if type(spec.get(key)) is not int or spec[key] <= 0:
            raise ValueError(f"{key} 값은 양의 정수여야 합니다.")
    bonus = spec.get(BONUS)
    if not isinstance(bonus, dict) or not all(type(bonus.get(k)) is int for k in ("attackFlat", "defenseFlat")):
        raise ValueError(f"{BONUS} 공격과 방어 보정값은 정수여야 합니다.")
    return spec


def definition():
    rules = catalog()
    try:
        return checked_staff(rules)
    except ValueError:
        return None


def source(pid, data):
    return f"{PREFIX}{data[world_channels.WORLD]}:{data[world_channels.SEASON]}:{pid}"


def untouched(db, items, pid, old):
    """지급 도입 전의 빈 가방과 미입장 시즌의 자동 지급품만 허용한다."""
    if not items:
        # 사용 종료된 지급품도 원천 ID를 보존한다. 지급 전의 구판 가방과 구분한다.
        issued = db.execute(
            "SELECT 1 FROM game.equipment_instances WHERE origin_contract_id=%s",
            (source(pid, old),),
        ).fetchone()
        return issued is None
    if len(items) != 1:
        return False
    item = items[0]
    # 장착 후 해제하거나 수리한 개체도 변경 버전이 남는다. 지급 당시 정의로 대조한다.
    spec = item[equipment.SNAPSHOT]
    return (
        item[equipment.DEFINITION] == STAFF
        and item[ORIGIN_CONTRACT] == source(pid, old)
        and item[equipment.EQUIPPED] is None
        and not item[equipment.TRANSFERRED]
        and item[equipment.VERSION] == INITIAL_VERSION
        and isinstance(spec, dict)
        and item[equipment.ITEM_VERSION] == spec.get(VERSION)
        and item[equipment.DURABILITY] == item[MAXIMUM] == spec.get(DURABILITY)
        and item[MAXIMUM] > 0
    )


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
