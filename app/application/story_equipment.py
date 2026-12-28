"""스토리 전용 시작 장비는 제작 및 판매 목록과 분리한다."""

from uuid import uuid4

from psycopg.types.json import Jsonb

from app.domain import story_regions
from app.domain.player import DATA, VERSION
from app.item_catalog import TRACE_STARTER, catalog
from app.postgres_game_inventory import history
from app.repositories.players import PLAYER_ID

STARTER_PREFIX = "starter-trace:"
ACQUIRED = "ACQUIRED"
MAX_DURABILITY = "maxDurability"
GRANTED = "traceStarterGranted"


def grant_trace_starter(db, player, now):
    """입장 트랜잭션의 캐릭터 잠금 아래 개체·이력·지급 표시를 함께 저장한다.

    검수 시 임시로 바꾼 스토리는 소유권 근거가 아니다. 재시도 시에는 회수된 장비도
    다시 만들지 않도록 지급 출처의 고유 제약을 함께 사용한다.
    """
    data = player[DATA]
    if data.get(story_regions.STORY_ID) != story_regions.TRACE or data.get(GRANTED):
        return
    if data.get(story_regions.OPEN_WORLD) or story_regions.REGION_REVIEW in data:
        return
    owner = player[PLAYER_ID]
    for key, spec in catalog()[TRACE_STARTER].items():
        source = f"{STARTER_PREFIX}{key}:{owner}"
        durability = spec[MAX_DURABILITY]
        item = db.execute(
            """INSERT INTO game.equipment_instances
               (id,owner_player_id,definition_id,definition_version,definition_snapshot,
                current_durability,max_durability,created_at,origin_contract_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (origin_contract_id) DO NOTHING RETURNING *""",
            (str(uuid4()), owner, key, spec[VERSION], Jsonb(spec), durability, durability, now, source),
        ).fetchone()
        if item:
            history(db, item, ACQUIRED, source, now)
    data[GRANTED] = True
