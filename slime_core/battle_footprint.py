"""전투 유닛의 표시 영역을 기준으로 이동 가능 위치를 계산한다."""
from slime_core.health_precision import read_health_hundredths


def battle_unit_size(unit):
    return unit.get('sizeClass') or ('large' if unit.get('appearance') == 'giant' else 'medium')


def battle_unit_cells(unit, position, definition):
    size = battle_unit_size(unit)
    tiles = 2 if size in ('large', 'huge') else 1
    x = min(position['column'], definition['columns'] - tiles)
    y = min(position['row'], definition['rows'] - tiles)
    return {(x + dx, y + dy) for dy in range(tiles) for dx in range(tiles)}


def battle_blocked_anchors(battle, unit, definition):
    blocked = {(cell['column'], cell['row']) for cell in battle['blocked']}
    for other in battle['units']:
        if other['id'] != unit['id'] and read_health_hundredths(other) > 0:
            blocked.update(battle_unit_cells(other, other['position'], definition))
    return [dict(column=x, row=y) for y in range(definition['rows']) for x in range(definition['columns'])
            if battle_unit_cells(unit, dict(column=x, row=y), definition) & blocked]
