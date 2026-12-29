"""야외 지도 조우 위치별 전장 후보와 고정 조우. 저장 전투는 이미 선택한 전장을 유지한다."""
from slime_engine.geometry import COLUMN, COLUMNS, ROW, ROWS
from app.domain.battle_footprint import ID, POSITION

MEADOW = "meadow"
GROVE = "grove"
MIST_LAKE = "mist-lake"
WIND_HILLS = "wind-hills"
REGIONAL_MAPS = frozenset((MEADOW, GROVE, MIST_LAKE, WIND_HILLS))
GUARDIAN = "meadow-strong"
GUARDIAN_ARENA = "meadow-guardian-ring"
FIELD_NAME = "name"
FIELD_ARENAS = "arenas"
REGION_ARENAS = "region_arenas"
MAP_REGIONS = "mapRegions"
REGIONS = "regions"
BATTLEFIELDS = "battlefields"
BLOCKED = "."


def region_candidates_for_map(map_id, catalog, terrain, arenas, walkable):
    """기동 시 영역과 일반 후보를 검증한다. 차단 칸은 후보를 만들지 않는다."""
    region_map = catalog[MAP_REGIONS][map_id]
    rows = region_map[ROWS]
    regions = region_map[REGIONS]
    if len(rows) != terrain[ROWS] or any(len(row) != terrain[COLUMNS] for row in rows):
        raise ValueError(f"{map_id} 영역과 지형 크기가 다릅니다.")
    pairs = {}
    for code, region in regions.items():
        pair = tuple(region[BATTLEFIELDS])
        if code == BLOCKED or len(pair) != 2 or len(set(pair)) != 2:
            raise ValueError("영역마다 서로 다른 일반 전장 두 개가 필요합니다.")
        pairs[code] = pair
    if GUARDIAN_ARENA in arenas or set(arenas) != {key for pair in pairs.values() for key in pair}:
        raise ValueError(f"{map_id} 영역과 일반 전장 목록이 다릅니다.")
    codes = set("".join(rows)) - {BLOCKED}
    if codes != set(pairs):
        raise ValueError(f"{map_id} 영역 코드가 일치하지 않습니다.")
    candidates = {(x, y): pairs[code] for y, row in enumerate(rows)
                  for x, code in enumerate(row) if code != BLOCKED}
    if not walkable.issubset(candidates):
        raise ValueError(f"{map_id} 통행 칸에 전투 영역이 없습니다.")
    return candidates


def encounter_candidates(field, monster):
    """배회 원점이나 플레이어가 아닌 조우 직전 몬스터 위치를 사용한다."""
    if REGION_ARENAS not in field:
        return field[FIELD_ARENAS]
    if field.get(FIELD_NAME) == MEADOW and monster[ID] == GUARDIAN:
        return (GUARDIAN_ARENA,)
    return position_candidates(field, monster.get(POSITION))


def position_candidates(field, position):
    if not isinstance(position, dict):
        return ()
    x, y = position.get(COLUMN), position.get(ROW)
    if type(x) is not int or type(y) is not int:
        return ()
    return field[REGION_ARENAS].get((x, y), ())
