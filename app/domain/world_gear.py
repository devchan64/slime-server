"""오픈월드 전용 장비 효과. 같은 도구를 여러 칸에 장착해도 한 번만 적용한다."""
from app.domain.battle_stats import DURABILITY, SLOTS
from app.domain.equipment_slots import ACCESSORY_SLOTS, LOADOUT
from app.domain.story_regions import is_world_player
from app.domain.health_precision import HEALTH_POINT_FRACTION_SCALE
from slime_engine.costs import EXTRA_COST
from slime_engine.field_encounter import TILES, within_field_range
from slime_engine.terrain_costs import COST_ROWS, FP, TILE_ID

DEFINITION_ID = "definitionId"
DISSECTION_KNIFE = "dissection-knife"
REED_BOOTS = "reed-boots"
CAMP_TARP = "camp-tarp"
STARLIGHT_SCOPE = "starlight-scope"
MONSTER_INCENSE = "monster-incense"
SLIME_PUDDING = "slime-pudding"
PRODUCTS = frozenset((DISSECTION_KNIFE, REED_BOOTS, CAMP_TARP, STARLIGHT_SCOPE, MONSTER_INCENSE, SLIME_PUDDING))
WETLANDS = frozenset(("mud", "reed-bed"))
MOVEMENT_COSTS = "movementCosts"
TOWN = "town"
PERSONAL_MARKERS = "personalMarkers"
CHANNEL = "channel"
INCENSE_RADIUS = 2


def equipped(data: dict, definition: str) -> bool:
    if not is_world_player(data):
        return False
    slots = data.get(LOADOUT, {}).get(SLOTS, {})
    return any(
        item and item.get(DEFINITION_ID) == definition and item.get(DURABILITY, 0) > 0
        for item in (slots.get(slot) for slot in ACCESSORY_SLOTS)
    )


def step_cost(tile, rule):
    if tile not in WETLANDS or not rule or not rule.get(EXTRA_COST):
        return rule
    return {**rule, EXTRA_COST: rule[EXTRA_COST] - 1}


def route_fields(data, fields, costs):
    """경로 계산용 필드만 복사해 다른 플레이어의 비용표와 전투 AP를 보존한다."""
    if not equipped(data, REED_BOOTS):
        return fields
    return {
        key: {**field, costs: {tile: step_cost(tile, rule) for tile, rule in field[costs].items()}}
        if field.get(costs) else field for key, field in fields.items()
    }


def movement_view(data, view):
    table = view.get(MOVEMENT_COSTS)
    if not table or not equipped(data, REED_BOOTS):
        return view
    rows = [{**row, FP: step_cost(row[TILE_ID], row[FP])} for row in table[COST_ROWS]]
    return {**view, MOVEMENT_COSTS: {**table, COST_ROWS: rows}}


def camp_bonus(data, field):
    return HEALTH_POINT_FRACTION_SCALE if not field.get(TOWN) and equipped(data, CAMP_TARP) else 0


def scout_ranges(data, ranges):
    if not equipped(data, STARLIGHT_SCOPE):
        return ranges
    return [{**row, TILES: row[TILES] + 1} for row in ranges]


def incense_active(data, channel, now):
    return is_world_player(data) and any(
        marker.get(DEFINITION_ID) == MONSTER_INCENSE and marker["mapId"] == channel
        and marker["createdAt"] <= now < marker["expiresAt"]
        and within_field_range(data["position"], marker["position"], INCENSE_RADIUS)
        for marker in data.get(PERSONAL_MARKERS, ())
    )
