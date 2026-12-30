"""원물 배치는 소유 캐릭터 행 잠금 안에서 수량형 재고와 함께 변경한다."""
from uuid import uuid4

from app.domain import item_codes, story_regions
from app.domain.rewards import can_consume

BATCHES = "rawMaterialBatches"
BATCH_ID = "batchId"
SEQUENCES = "itemSequences"
DIRECT = "direct"
QUANTITY = "quantity"
VERSION = "version"
PROTECTED = "protected"
RESERVED = "reservedQuantity"
SOURCE = "source"
SOURCE_ID = "sourceId"
LEGACY = "legacy"
BATTLE = "battle"
SUBSTITUTE = "substituteHunt"
PARCEL = "parcel"
SUPPORT = "supportReward"
PRESERVATION = "preservation"
UNKNOWN = "unrecorded"
DAMAGED = "damaged"
NORMAL = "normal"
INTACT = "intact"


def ordinary_preservation(level):
    """일반 기본 공격과 대체 사냥에 적용할 원물 상태다. 정제 품질과 별개다."""
    if type(level) is not int or level < 1:
        return DAMAGED
    return INTACT if level >= 4 else NORMAL


def _batch(quantity, source, source_id):
    return dict(batchId=str(uuid4()), version=1, quantity=quantity, source=source,
                sourceId=source_id, protected=False, reservedQuantity=0)


def _checked(data, key):
    """이전 저장본은 배치가 없다. 기록을 시작한 품목의 불일치는 자동 복구하지 않는다."""
    groups = data.get(BATCHES, {})
    if not isinstance(groups, dict):
        raise ValueError("원물 배치 목록을 확인하세요.")
    if key not in groups:
        return None
    rows = groups[key]
    if not isinstance(rows, list):
        raise ValueError("원물 배치 형식을 확인하세요.")
    seen = set()
    total = 0
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get(BATCH_ID), str)
                or not row[BATCH_ID] or row[BATCH_ID] in seen
                or type(row.get(VERSION)) is not int or row[VERSION] < 1
                or type(row.get(PROTECTED)) is not bool
                or type(row.get(QUANTITY)) is not int or row[QUANTITY] < 1
                or type(row.get(RESERVED)) is not int or not 0 <= row[RESERVED] <= row[QUANTITY]):
            raise ValueError("원물 배치 상태를 확인하세요.")
        if SEQUENCES in row and (not isinstance(row[SEQUENCES], list) or len(row[SEQUENCES]) != row[QUANTITY]):
            raise ValueError("원물 지급 순번을 확인하세요.")
        seen.add(row[BATCH_ID])
        total += row[QUANTITY]
    count = data.get(item_codes.RAW_STOCK, {}).get(key, 0)
    if type(count) is not int or count != total:
        raise ValueError("원물 배치와 보유량이 일치하지 않습니다.")
    return rows


def _free(row):
    return 0 if row[PROTECTED] else row[QUANTITY] - row[RESERVED]


def available(data, key, group=item_codes.RAW_STOCK):
    if group == item_codes.RAW_STOCK:
        rows = _checked(data, key)
        if rows is not None:
            return sum(_free(row) for row in rows)
    return data.get(group, {}).get(key, 0)


def credit(data, key, quantity, source, source_id, *, preservation=UNKNOWN):
    """출처 없는 기존 수량과 신규 지급량을 합쳐 전투 획득으로 기록하지 않는다."""
    rows = _checked(data, key)
    count = data.get(item_codes.RAW_STOCK, {}).get(key, 0)
    if type(count) is not int or count < 0 or type(quantity) is not int or quantity <= 0:
        raise ValueError("원물 지급 수량을 확인하세요.")
    if rows is not None or data.get(story_regions.OPEN_WORLD):
        if rows is None:
            rows = [_batch(count, LEGACY, None)] if count else []
            data.setdefault(BATCHES, {})[key] = rows
        rows.append(dict(_batch(quantity, source, source_id), preservation=preservation))
    data.setdefault(item_codes.RAW_STOCK, {})[key] = count + quantity


def _remove_free(row, quantity):
    """예약 수량은 앞쪽에 남기고 미예약분 끝에서 순번을 꺼낸다."""
    row[QUANTITY] -= quantity
    if SEQUENCES in row:
        removed = row[SEQUENCES][-quantity:]
        del row[SEQUENCES][-quantity:]
        return {SEQUENCES: removed}
    return {}


def consume(data, key, quantity):
    """자동 차감은 먼저 들어온 미보호·미예약분부터 사용한다. 부족하면 그대로 둔다."""
    rows = _checked(data, key)
    if not can_consume(available(data, key), quantity):
        raise ValueError("사용 가능한 원물이 부족합니다.")
    if rows is not None:
        remaining = quantity
        for row in rows:
            used = min(remaining, _free(row))
            if used:
                _remove_free(row, used)
                row[VERSION] += 1
                remaining -= used
            if not remaining:
                break
        rows[:] = [row for row in rows if row[QUANTITY]]
    stock = data[item_codes.RAW_STOCK]
    stock[key] -= quantity
    if not stock[key]:
        del stock[key]


def batches(data, key):
    """기존 수량은 최초 보호 변경 전까지 읽기 전용 식별자로 표시한다."""
    rows = _checked(data, key)
    if rows is None:
        count = available(data, key)
        rows = [dict(batchId=LEGACY, version=1, quantity=count, source=LEGACY,
                     protected=False, reservedQuantity=0)] if count else []
    return [dict(batchId=row[BATCH_ID], version=row[VERSION], quantity=row[QUANTITY],
                 source=row[SOURCE], protected=row[PROTECTED], reservedQuantity=row[RESERVED],
                 deliveryQuantity=delivery_quantity(data, row, data.get(OWNER)),
                 direct=row.get(DIRECT, False), preservation=row.get(PRESERVATION, UNKNOWN), availableQuantity=_free(row)) for row in rows]


def set_protection(data, key, batch_id, version, quantity, protected):
    """원본의 미예약분만 분할한다. 이미 다른 표시가 적용된 요청은 대체 배치 없이 거절한다."""
    rows = _checked(data, key)
    legacy = rows is None
    if legacy:
        count = available(data, key)
        if batch_id != LEGACY or not can_consume(count, quantity):
            raise ValueError("기존 보유량이 변경됐습니다.")
        rows = [_batch(count, LEGACY, None)]
        row = rows[0]
    else:
        row = next((entry for entry in rows if entry[BATCH_ID] == batch_id), None)
    if (not row or type(version) is not int or version != row[VERSION]
            or type(protected) is not bool or protected == row[PROTECTED]
            or not can_consume(row[QUANTITY] - row[RESERVED], quantity)):
        raise ValueError("배치 수량과 보호 상태를 다시 확인하세요.")
    if quantity == row[QUANTITY]:
        row[PROTECTED] = protected
    else:
        split = _remove_free(row, quantity)
        rows.append(dict(row, **split, batchId=str(uuid4()), version=1, quantity=quantity,
                         protected=protected, reservedQuantity=0))
    row[VERSION] += 1
    if legacy:
        data.setdefault(BATCHES, {})[key] = rows


def consume_selected(data, key, quantity, *, batch_id, version, source):
    """품목·출처·버전이 일치한 지정 배치 하나에서만 차감한다. 미달분은 대체하지 않는다."""
    rows = _checked(data, key)
    if rows is None:
        if batch_id != LEGACY or version != 1 or source != LEGACY:
            raise ValueError("기존 원물의 출처가 변경됐습니다.")
        consume(data, key, quantity)
        return
    row = next((entry for entry in rows if entry[BATCH_ID] == batch_id), None)
    if (not row or row[VERSION] != version or row[SOURCE] != source
            or not can_consume(_free(row), quantity)):
        raise ValueError("선택한 원물 배치를 다시 확인하세요.")
    _remove_free(row, quantity)
    row[VERSION] += 1
    if not row[QUANTITY]:
        rows.remove(row)
    stock = data[item_codes.RAW_STOCK]
    stock[key] -= quantity
    if not stock[key]:
        del stock[key]


FIRST_RECIPIENT = "firstRecipient"
OWNER = "worldRawOwner"
TRANSFERRED = "transferred"


def delivery_quantity(data, row, owner):
    """직접 지급 시 기록한 시즌과 최초 수령자가 맞는 자유분만 허용한다."""
    from app.domain import world_channels

    if (not owner or data.get(OWNER) != owner or row.get(FIRST_RECIPIENT) != owner
            or not story_regions.is_world_player(data) or row.get(SOURCE) != BATTLE
            or row.get(DIRECT) is not True or not row.get(SOURCE_ID) or not row.get(SEQUENCES)
            or row.get(TRANSFERRED) is not False or row.get(PRESERVATION) not in (NORMAL, INTACT)
            or not all(data.get(key) and data[key] == row.get(key)
                       for key in (world_channels.WORLD, world_channels.SEASON))):
        return 0
    return _free(row)


def delivery_rows(data, key, quality, owner):
    for row in _checked(data, key) or ():
        if row.get(PRESERVATION) == quality:
            count = delivery_quantity(data, row, owner)
            if count:
                yield row, count
