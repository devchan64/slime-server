"""전용 캐릭터의 시즌별 지급 장비는 제작 목록과 분리한다."""
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.application import season_equipment as equipment
from app.domain import game_states, world_channels
from app.domain.player import VERSION
from app.domain.starter_equipment import CRAFT, DURABILITY, STAFF, checked_staff
from app.item_catalog import catalog
from app.postgres_game_inventory import ORIGIN_CONTRACT, history

PREFIX = "starter-world:"
MAXIMUM = "max_durability"
INITIAL_VERSION = 1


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
