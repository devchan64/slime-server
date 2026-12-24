"""전투 표현용 논리 방향. 이동·사거리·피해 판정에는 사용하지 않는다."""
FACING_VECTORS = {
    'column_positive': (1, 0), 'column_negative': (-1, 0),
    'row_positive': (0, 1), 'row_negative': (0, -1),
}
DEFAULT_FACING = 'row_positive'


def facing_toward(origin, target, previous=DEFAULT_FACING):
    if type(previous) is not str or previous not in FACING_VECTORS:
        raise ValueError('지원하지 않는 전투 논리 방향입니다.')
    for point in (origin, target):
        if type(point) is not dict or set(point) != {'column', 'row'} or any(type(v) is not int for v in point.values()):
            raise ValueError('전투 방향 계산에는 정수 column/row 좌표가 필요합니다.')
    dc, dr = target['column'] - origin['column'], target['row'] - origin['row']
    if not dc and not dr:
        return previous
    # 원거리 대각 대상은 큰 변화 축을 사용하고 동률이면 column 축을 사용한다.
    if abs(dc) >= abs(dr):
        return 'column_positive' if dc > 0 else 'column_negative'
    return 'row_positive' if dr > 0 else 'row_negative'


def movement_facings(origin, route):
    facings = []
    for target in route:
        if abs(target['column'] - origin['column']) + abs(target['row'] - origin['row']) != 1:
            raise ValueError('이동 방향 기록에는 인접한 실제 경로가 필요합니다.')
        facings.append(facing_toward(origin, target))
        origin = target
    if not facings:
        raise ValueError('이동 방향 기록의 경로가 비어 있습니다.')
    return facings


def validate_visual_state(battle):
    if 'visualVersion' not in battle:
        return
    if type(battle['visualVersion']) is not int or battle['visualVersion'] != 1:
        raise ValueError('지원하지 않는 전투 표현 버전입니다.')
    for unit in battle['units']:
        value = unit.get('facing')
        if type(value) is not str or value not in FACING_VECTORS:
            raise ValueError('전투 유닛의 논리 방향이 누락되었거나 올바르지 않습니다.')
