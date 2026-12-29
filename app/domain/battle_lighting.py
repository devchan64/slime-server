"""야외 배치물에 연결된 조명을 해당 지역의 전장 배치물에 맞춘다."""
from slime_engine.field import OBJECTS, OBJECT_KIND, TEXTURE
from slime_engine.billboard import POSITION

LANTERN_WOOD = "lantern-wood"
AMBIENT_TINT = "ambientTint"
TERRAIN_EFFECTS = "terrainEffects"
LIGHTING_KEYS = (AMBIENT_TINT, TERRAIN_EFFECTS)
OBJECT_ID = "objectId"
ID = "id"
GLOW = "glow"


def battle_lighting(map_id: str, outdoor: dict, scenery: list[dict]) -> dict:
    """전투 생성 시 같은 질감의 야외 발광 설정만 복사한다. 야외 절대 좌표는 전장에서 무효다."""
    if map_id != LANTERN_WOOD:
        return {}
    lighting = {AMBIENT_TINT: outdoor[AMBIENT_TINT]} if AMBIENT_TINT in outdoor else {}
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
        lighting[TERRAIN_EFFECTS] = effects
    return lighting
