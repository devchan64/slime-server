"""월드 사냥의 해부 담당과 처치 근거. 전투에 저장한 사본만 정산에 쓴다."""
from copy import deepcopy

from slime_engine.costs import BASIS_POINTS

from app.domain import encounter_arenas, game_states, raw_stock, world_gear
from app.domain.battle_footprint import APPEARANCE, ID, UNITS
from app.domain.battle_stats import HP
from app.domain.world_hunt_fields import (
    FINISHES, DROPS, MATERIAL, MATERIALS, CHANCE, EVIDENCE, ENGAGEMENT, KILL, SAMPLE, UNDAMAGED,
)
from app.domain.battle_skills import SKILL_ID

SIDE = "side"
PARTY = "partyId"
USABLE = "usable"
LEARNED = "learned"
REPORT = "dissection"
REPORT_LEVEL = "usableLevel"
SNAPSHOT = "dissectionSnapshot"
LEVEL = "dissectionLevel"
SKILLS = "skills"
LOCKS = "skillUseLocks"
OPERATOR = "operatorId"
ORIGIN = "dissectionSourceId"
POLICY = "policy"
FIELD_INSTANCE = "monsterInstanceId"
ACTION = "action"
LEVEL_USED = "level"
KNIFE_BONUS = "knifeBonus"


def proficiency(data, policy):
    skill = policy[SKILL_ID]
    learned = skill in data.get(SKILLS, {})
    locks = data.get(LOCKS, {})
    level = data.get(SKILLS, {}).get(skill)
    usable = (learned and isinstance(locks, dict) and not locks.get(skill)
              and type(level) is int and level >= 0)
    result = dict(learned=learned, usable=usable, level=level if usable else 0)
    if usable and level > 0 and world_gear.equipped(data, world_gear.DISSECTION_KNIFE):
        result[KNIFE_BONUS] = True
    return result


def freeze(battle, policy, participants):
    """편성 확정 시 원본 ID와 전투 ID 순으로 동률을 판정한다. 대여자는 계약 사본만 쓴다."""
    candidates = [dict(proficiency(data, policy), operatorId=unit, dissectionSourceId=source)
                  for unit, source, data in participants]
    chosen = min(candidates, key=lambda row: (-row[LEVEL_USED], row[ORIGIN], row[OPERATOR]))
    battle[SNAPSHOT] = dict(chosen, policy=deepcopy(policy))
    battle[LEVEL] = chosen[LEVEL_USED]
    battle.setdefault(FINISHES, {})


def record_finish(battle, actor, target, sequence, action, damage, skill):
    """실제 피격자별 첫 치명타만 보존한다. 관전 로그 순환 삭제와 무관하다."""
    if FINISHES not in battle or target[HP] > 0 or not damage or damage < 0:
        return
    if action not in (game_states.ACTION_ATTACK, game_states.ACTION_SKILL):
        return
    battle[FINISHES].setdefault(target[ID], dict(
        battleId=battle[ID], monsterInstanceId=battle[FIELD_INSTANCE], unitId=target[ID],
        speciesId=target[APPEARANCE], attackerId=actor[ID], sequence=sequence,
        action=action, actionId=skill, damage=damage))


PRESERVE = "preserve_strike"
PRESERVE_COST = 4
ACTION_ID = "actionId"
MAP_ID = "mapId"
MONSTER_ID = "monsterId"
STORY_SCENE = "storySceneId"


def can_preserve(battle):
    """필드 전투는 한 종류의 적과 드롭 표를 공유한다. 변이 여부는 판정에 쓰지 않는다."""
    guardian = (battle.get(MAP_ID) == encounter_arenas.MEADOW
                and battle.get(MONSTER_ID) == encounter_arenas.GUARDIAN)
    return (FINISHES in battle and STORY_SCENE not in battle and not guardian
            and any(item.get(CHANCE, 0) > 0 for item in battle.get(DROPS, {}).get(MATERIALS, ())))


def preserve_damage(maximum):
    return max(1, maximum * 4 // 5) if maximum > 0 else 0


def preserve_quality(battle):
    return raw_stock.INTACT if battle[SNAPSHOT][LEVEL_USED] >= 1 else raw_stock.NORMAL


def condition(battle, target):
    if FINISHES not in battle:
        return raw_stock.UNKNOWN
    record = battle[FINISHES].get(target[ID])
    if not record or record["speciesId"] != target[APPEARANCE] or record["battleId"] != battle[ID]:
        raise ValueError("월드 전투의 처치 기록을 확인하세요.")
    level = battle[SNAPSHOT][LEVEL_USED]
    if record[ACTION] == game_states.ACTION_SKILL:
        return raw_stock.NORMAL if level else raw_stock.DAMAGED
    if record.get(ACTION_ID) == PRESERVE:
        return preserve_quality(battle)
    # 처치 시점에 장비를 다시 읽지 않는다. 추첨과 담당자 선발에는 원래 숙련도를 쓴다.
    bonus = int(battle[SNAPSHOT].get(KNIFE_BONUS) is True)
    return raw_stock.ordinary_preservation(level + bonus)


ROLLS = "lootRolls"
UNIT = "unitId"
SPECIES = "speciesId"
ACTORS = "worldBattleActors"
RECIPIENTS = "worldDropRecipients"


LOSS_THRESHOLD = BASIS_POINTS // 2
LOSS_ROLLS = "lossRolls"
LOST_MATERIALS = "lostMaterials"
PARTICIPANTS = "participants"


def distribution(battle):
    """분실 전 품목 순번과 일반 파티의 배정 차례를 유지한다. 대여 배정표는 잔존분만 센다."""
    recipients = battle.get(RECIPIENTS)
    players = sorted(battle[PARTICIPANTS])
    positions, retained = {}, {}
    cursor = 0
    for roll in battle[ROLLS]:
        key = roll[MATERIAL]
        losses = roll.get(LOSS_ROLLS)
        count = len(losses) if losses is not None else roll[raw_stock.QUANTITY]
        delivered = 0
        for index in range(count):
            sequence = positions.get(key, 0) + 1
            positions[key] = sequence
            owner = players[cursor % len(players)]
            cursor += 1
            lost = losses is not None and losses[index] < LOSS_THRESHOLD
            if not lost:
                delivered += 1
                if recipients is not None:
                    offset = retained.get(key, 0)
                    owner = recipients[key][offset]
                    retained[key] = offset + 1
            yield roll, sequence, owner, lost
        if delivered != roll[raw_stock.QUANTITY]:
            raise ValueError("도주 분실 수량을 확인하세요.")


def allocated(battle, pid):
    current, numbers = None, []
    for roll, sequence, owner, lost in distribution(battle):
        if lost or owner != pid:
            continue
        if current is not roll:
            if numbers:
                yield current, numbers
            current, numbers = roll, []
        numbers.append(sequence)
    if numbers:
        yield current, numbers


def grant(data, battle, pid, materials, now):
    """최종 지급분만 배치화한다. 직접 행동이 없는 동료와 소유자 보관함에는 연구를 부여하지 않는다."""
    from app.domain import world_channels, world_research

    direct = pid in battle.get(ACTORS, ())
    evidence = data.setdefault(EVIDENCE, {}) if direct else {}
    origin = dict(battleId=battle[ID], recordedAt=now, version=1)
    if direct:
        for unit in battle[UNITS]:
            if unit[SIDE] != game_states.ENEMY_SIDE:
                continue
            world_research.encounter(data, battle, unit, origin)
    remaining = {item[MATERIAL]: item[raw_stock.QUANTITY] for item in materials}
    for roll, numbers in allocated(battle, pid):
        key = roll[MATERIAL]
        species = roll[SPECIES]
        quality = roll[raw_stock.PRESERVATION]
        remaining[key] -= len(numbers)
        if remaining[key] < 0:
            raise ValueError("원물 분배 수량을 확인하세요.")
        raw_stock.credit(data, key, len(numbers), raw_stock.BATTLE, battle[ID], preservation=quality)
        batch = data[raw_stock.BATCHES][key][-1]
        batch.update(unitId=roll[UNIT], speciesId=species, itemSequences=numbers, direct=direct)
        if direct:
            if data.get(world_channels.WORLD) and data.get(world_channels.SEASON):
                data[raw_stock.OWNER] = pid
                batch.update(world_channels.scope(data), firstRecipient=pid, transferred=False)
            evidence[species].setdefault(world_research.LOOT, {}).setdefault(key, dict(origin, unitId=roll[UNIT]))
        if direct and quality in (raw_stock.NORMAL, raw_stock.INTACT):
            sample = dict(origin, unitId=roll[UNIT], materialId=key, itemSequence=numbers[0], preservation=quality)
            evidence[species][world_research.LOOT][key].setdefault(SAMPLE, sample)
            evidence[species].setdefault(SAMPLE, sample)
            if quality == raw_stock.INTACT:
                evidence[species].setdefault(UNDAMAGED, sample)
    if any(remaining.values()):
        raise ValueError("원물 분배 기록이 누락되었습니다.")


def support_origins(battle, supporter):
    """분배 원장의 지원자 순번만 보관한다. 전투 참가자 ID는 수령 자료에 넣지 않는다."""
    return [dict(battleId=battle[ID], unitId=roll[UNIT], speciesId=roll[SPECIES],
                 materialId=roll[MATERIAL], preservation=roll[raw_stock.PRESERVATION],
                 itemSequences=numbers)
            for roll, numbers in allocated(battle, supporter)]


def receive_support(data, reward_id, materials, origins):
    """수령 전 원본 개수와 순번을 대조한다. 지원 원물은 직접 참여 근거를 만들지 않는다."""
    remaining = {item[MATERIAL]: item[raw_stock.QUANTITY] for item in materials}
    seen = set()
    for origin in origins:
        key = origin[MATERIAL]
        numbers = origin[raw_stock.SEQUENCES]
        for number in numbers:
            if type(number) is not int or number < 1 or (key, number) in seen:
                raise ValueError("지원 원물의 순번이 올바르지 않습니다.")
            seen.add((key, number))
        if not numbers or key not in remaining:
            raise ValueError("지원 원물의 배치가 올바르지 않습니다.")
        remaining[key] -= len(numbers)
    if any(remaining.values()):
        raise ValueError("지원 원물의 분배 수량이 다릅니다.")
    for origin in origins:
        key = origin[MATERIAL]
        raw_stock.credit(data, key, len(origin[raw_stock.SEQUENCES]), raw_stock.SUPPORT, reward_id,
                         preservation=origin[raw_stock.PRESERVATION])
        data[raw_stock.BATCHES][key][-1].update(origin, direct=False)


PRESERVATION_COUNTS = "preservationCounts"
REPORT_QUALITIES = (raw_stock.DAMAGED, raw_stock.NORMAL, raw_stock.INTACT)


def solo_report(result, battle, player_id):
    """개인 지급 수량과 일치할 때만 최근 결과 사본에 품질을 붙인다. 정산 영수증은 유지한다."""
    report = dissection_report(result, battle, player_id)
    if not result.get(MATERIALS) or not battle.get(ROLLS) or FINISHES not in battle:
        return report
    if PARTY in battle or STORY_SCENE in battle or battle.get(PARTICIPANTS) != [player_id]:
        return report
    counts = {}
    for roll, numbers in allocated(battle, player_id):
        quality = roll.get(raw_stock.PRESERVATION)
        if quality in REPORT_QUALITIES:
            by_quality = counts.setdefault(roll[MATERIAL], {})
            by_quality[quality] = by_quality.get(quality, 0) + len(numbers)
    materials = []
    for entry in result[MATERIALS]:
        grades = counts.get(entry[MATERIAL])
        if grades and sum(grades.values()) == entry[raw_stock.QUANTITY]:
            entry = dict(entry, preservationCounts=grades)
        materials.append(entry)
    return dict(report, materials=materials)


def dissection_report(result, battle, player_id):
    """단독 사냥에서 실제 추첨에 사용한 양수 숙련도만 표시한다. 원래 영수증은 변경하지 않는다."""
    snapshot = battle.get(SNAPSHOT)
    if not isinstance(snapshot, dict) or STORY_SCENE in battle or PARTY in battle:
        return result
    if battle.get(PARTICIPANTS) != [player_id] or snapshot.get(OPERATOR) != player_id or snapshot.get(ORIGIN) != player_id:
        return result
    # 대여 동료는 참가자 목록에 없는 아군이므로 편성도 확인한다.
    allies = [unit.get(ID) for unit in battle.get(UNITS, ()) if unit.get(SIDE) == game_states.ALLY_SIDE]
    if allies != [player_id] or snapshot.get(USABLE) is not True or snapshot.get(LEARNED) is not True:
        return result
    level = snapshot.get(LEVEL_USED)
    if type(level) is not int or level <= 0 or level != battle.get(LEVEL):
        return result
    # 추첨에 실패해도 품질은 판정한다. 재료 추첨 자체가 없으면 적용 표시를 생략한다.
    if not any(roll.get(raw_stock.PRESERVATION) in (raw_stock.NORMAL, raw_stock.INTACT) for roll in battle.get(ROLLS, ())):
        return result
    report = {OPERATOR: player_id, REPORT_LEVEL: level}
    # 혼합 처치에서는 일반 공격으로 쓰러뜨린 적의 재료 판정에만 도구 보정이 붙는다.
    if snapshot.get(KNIFE_BONUS) is True:
        for roll in battle[ROLLS]:
            finish = battle.get(FINISHES, {}).get(roll.get(UNIT), {})
            if (finish.get(ACTION) == game_states.ACTION_ATTACK and finish.get(ACTION_ID) != PRESERVE
                    and roll.get(raw_stock.PRESERVATION) == raw_stock.ordinary_preservation(level + 1)):
                report[KNIFE_BONUS] = True
                break
    return {**result, REPORT: report}
