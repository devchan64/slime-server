"""야외 배치물에 연결된 조명을 해당 지역의 전장 배치물에 맞춘다."""
from slime_engine.battlefield import BLOCKED_CELLS
from slime_engine.geometry import COLUMN, COLUMNS, ROW, ROWS, grid_distance, point
from slime_engine.field import OBJECTS, OBJECT_KIND, TEXTURE
from slime_engine.billboard import POSITION

MIST_LAKE = "mist-lake"
FOG = "fog"
FOG_VERSION = 2
LANTERN_WOOD = "lantern-wood"
MOSS_CLEARING = "moss-clearing"
AMBIENT_TINT = "ambientTint"
TERRAIN_EFFECTS = "terrainEffects"
LIGHTING_KEYS = (AMBIENT_TINT, TERRAIN_EFFECTS)
OBJECT_ID = "objectId"
ID = "id"
GLOW = "glow"
FIREFLIES = "fireflies"
MOTHS = "moths"
VERSION = "version"
SWARM_VERSION = 2


def battle_fog(outdoor: dict, board: dict, region_cells) -> dict:
    """조우 영역의 무게중심 주변을 전장 크기로 잘라 안개 밀도와 시트 배율을 유지한다."""
    cells = list(region_cells)
    if not cells:
        return {}
    width, height = board[COLUMNS], board[ROWS]
    left = sum(x for x, _ in cells) // len(cells) - width // 2
    top = sum(y for _, y in cells) // len(cells) - height // 2
    fog = []
    for effect in outdoor.get(TERRAIN_EFFECTS, []):
        if effect.get(OBJECT_KIND) != FOG or effect.get(VERSION) != FOG_VERSION:
            continue
        x, y = point(effect[POSITION])
        if left <= x < left + width and top <= y < top + height:
            fog.append({**effect, POSITION: {COLUMN: x - left, ROW: y - top}})
    return {TERRAIN_EFFECTS: fog} if fog else {}


def _battle_swarms(outdoor_effects: list[dict], scenery: list[dict], glows: list[dict]) -> list[dict]:
    """작은 전장에는 종류별 한 무리만 둔다. 나방은 발광 버섯 곁에, 반딧불이는 먼 식생에 둔다."""
    hosts = {effect[OBJECT_ID] for effect in glows}
    plants = [obj for obj in scenery if obj.get(POSITION) and not obj.get(BLOCKED_CELLS)]
    mushroom = next((obj for obj in plants if obj.get(ID) in hosts), None)
    if not mushroom:
        return []

    center = mushroom[POSITION]
    # 발광 갓에 작은 날개가 묻히지 않도록 가까운 비발광 식생을 우선한다.
    nearby = [obj[POSITION] for obj in plants if obj.get(ID) not in hosts]
    moth_position = min(nearby, key=lambda pos: grid_distance(center, pos), default=center)
    anchors = {MOTHS: moth_position}
    other_positions = [obj[POSITION] for obj in plants if obj[POSITION] != moth_position]
    if other_positions:
        anchors[FIREFLIES] = max(other_positions, key=lambda pos: grid_distance(anchors[MOTHS], pos))

    swarms = []
    for effect in outdoor_effects:
        kind = effect.get(OBJECT_KIND)
        if effect.get(VERSION) != SWARM_VERSION or kind not in anchors or effect.get(OBJECT_ID):
            continue
        swarms.append({**effect, POSITION: dict(anchors.pop(kind))})
    return swarms


def battle_lighting(map_id: str, outdoor: dict, scenery: list[dict]) -> dict:
    """야외 조명을 전투 생성 시 고정한다. 등불 숲의 추가 효과만 전장 배치물에 맞춘다."""
    if map_id not in (LANTERN_WOOD, MOSS_CLEARING):
        return {}
    lighting = {AMBIENT_TINT: outdoor[AMBIENT_TINT]} if AMBIENT_TINT in outdoor else {}
    if map_id == MOSS_CLEARING:
        return lighting
    textures = {obj[ID]: obj[TEXTURE] for obj in outdoor.get(OBJECTS, []) if TEXTURE in obj}
    profiles = {}
    for effect in outdoor.get(TERRAIN_EFFECTS, []):
        texture = textures.get(effect.get(OBJECT_ID))
        if texture and effect.get(OBJECT_KIND) == GLOW and not effect.get(POSITION):
            # 같은 질감의 첫 야외 개체에서 높이와 점멸 주기를 함께 가져온다.
            profiles.setdefault(texture, effect)
    effects = []
    for obj in scenery:
        profile = profiles.get(obj.get(TEXTURE))
        if profile:
            effects.append({**profile, ID: f"{profile[ID]}-{obj[ID]}", OBJECT_ID: obj[ID]})
    if effects:
        swarms = _battle_swarms(outdoor.get(TERRAIN_EFFECTS, []), scenery, effects)
        lighting[TERRAIN_EFFECTS] = effects + swarms
    return lighting
