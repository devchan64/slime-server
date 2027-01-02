"""첫 호위의 중간 정산과 자유 행동. SC0003의 도착 체크포인트 안에서만 진행한다."""
from types import SimpleNamespace
from enum import StrEnum
import json
from pathlib import Path

from app import rule_codes
from app.domain import swordplay
from app.domain.skill_loadout import LOADOUT_LIMIT, SKILL_INDEX
from app.domain.vitality import player_health
from app.domain.spawn_count import spawned_enemy_count
from app.field_monster_view import SPECIES_ID
from app.domain.battle_stats import MAIN_HAND, LONGSWORD_TECHNIQUE as CUT, PHYSICAL_ACTIVITY as ATTACK, SLOTS
from app.combat_stats import LOADOUT, SKILLS
from app.longsword_identifiers import BATTLE_ACTION_LOADOUT, BATTLE_SKILL_LOADOUT
from app.learning_policy import grant_skill
from app.postgres_game_inventory import STARTER_SOURCE, apply_healing, catalog, equip, refresh
from app.domain import game_states
from app.domain.monster_species import FIELD_RABBIT as RABBIT, REED_CRAWLER as CRAWLER
from app.domain.rewards import COINS, apply_currency_reward
from app.postgres_game_achievements import has_completed_species_hunt
from app.rule_errors import require

SCENE = "CS-GARAM-SC0003"
ARRIVAL = "step-06"
WALK = "doyunWalk"
PLAYBACK = "garamPlayback"
PROGRESS = "firstEscort"
RECEIPT = "escortPayment"
FEE = 150
PRACTICE_CRAWLER_HP = 12
PARTY_ID = "partyId"
COMMAND = "ESCORT_"
MEADOW = "meadow"
CITY = "iseulon"
LORE = "monster_lore"
DISSECTION = game_states.MONSTER_DISSECTION
LITERACY = "literacy"
LORE_CARD = "monster-lore-card"
DISSECTION_CARD = "monster-dissection-card"
MATERIALS = "materials"
JELLY = "protein-jelly"
RABBIT_FIBER = "rabbit-fiber"
MATERIAL_ID = "materialId"
NEW_HUNT = "newHunt"
STOP = "stop"
SPEAKING = "speaking"
SLIME = "slime"
SCRIPT = Path(__file__).with_name("first-hunt-main.json")
PASSAGES = json.loads(SCRIPT.read_text(encoding="utf-8"))
TOWER_TURNS = 5
TURN_COUNT = sum(map(len, PASSAGES.values()))


class Stop(StrEnum):
    START = "start"
    CRAWLER = "crawlerTrail"
    SLIME = "slimeTrail"
    ROAD = "road"
    DELIVERY = "delivery"
    PAYMENT = "payment"
    JELLY = "jelly"
    GUILD = "guild"
    TRAINING = "training"
    LESSON = "lesson"
    DETOUR = "detour"
    SHOP = "shop"
    STUDY = "study"
    RABBIT = "rabbit"
    HUNT = "hunt"
    RETURN = "return"
    GROW = "grow"


# 자유 행동 중에는 시설·몬스터를 선택할 수 있고, 대화 재개 위치만 검사한다.
DESTINATIONS = {
    Stop.CRAWLER: (MEADOW, 9, 6),
    Stop.SLIME: (MEADOW, 10, 3),
    Stop.ROAD: (MEADOW, 16, 0),
    Stop.DELIVERY: (CITY, 14, 29),
    Stop.GUILD: (CITY, 12, 13),
    Stop.SHOP: (CITY, 23, 15),
    Stop.RABBIT: (MEADOW, 16, 11),
}
ORDER = list(Stop)
HUNTS = {Stop.CRAWLER: CRAWLER, Stop.SLIME: SLIME}
LEARNING = {Stop.TRAINING, Stop.STUDY, Stop.GROW}
PRACTICE = LEARNING | {Stop.HUNT, *HUNTS}


def practice_target(data: dict, map_id: str, species: str) -> bool:
    """첫 호위의 지정 길목에서 해당 종을 처음 잡을 때까지만 개인 실습으로 판정한다."""
    if map_id != MEADOW or data.get(PARTY_ID):
        return False
    progress = data.get(PLAYBACK, {}).get(PROGRESS) or {}
    return HUNTS.get(progress.get(STOP)) == species and not has_completed_species_hunt(data, species)


def encounter_count(data: dict, map_id: str, monster: dict, encounter: dict) -> int:
    """정찰과 전투가 같은 수를 사용하며 공유 필드의 출현 수는 보존한다."""
    count = spawned_enemy_count(monster, encounter)
    if encounter[SPECIES_ID] == SLIME and practice_target(data, map_id, SLIME):
        return 1
    return count


def begin(data, scene, step):
    """기존 탑 도착 저장은 유지하고 새로 수레 연출을 마칠 때만 시작한다."""
    if (scene, step) == (SCENE, WALK) and RECEIPT not in data:
        data[PLAYBACK][PROGRESS] = dict(stop=Stop.START)


def route(data, scene, step):
    if (scene, step) == (SCENE, ARRIVAL):
        return data.get(PLAYBACK, {}).get(PROGRESS)


def ensure_practice_fiber(data: dict, defeated_species: set[str], materials: list[dict]) -> None:
    """승리 후 개인별 분배와 첫 사냥 업적 기록 사이에서만 실습자의 부족분을 채운다."""
    if RABBIT not in defeated_species or DISSECTION not in data.get(SKILLS, {}):
        return
    progress = data.get(PLAYBACK, {}).get(PROGRESS)
    if not progress or progress.get(STOP) != Stop.HUNT or not progress.get(NEW_HUNT):
        return
    if has_completed_species_hunt(data, RABBIT):
        return
    if not any(item[MATERIAL_ID] == RABBIT_FIBER for item in materials):
        materials.append(dict(materialId=RABBIT_FIBER, quantity=1))


def split_passages(narration, original):
    """발행 전 실행본의 탑 대사와 개발 DB에서 추가한 구간 대사를 구분한다."""
    # 개발 대본에서 줄 수가 바뀌어도 다음 구간의 대사를 앞당겨 노출하지 않는다.
    if len(narration) != TURN_COUNT + TOWER_TURNS:
        tower = narration if len(narration) == TOWER_TURNS else original[-TOWER_TURNS:]
        return PASSAGES, tower
    sections = {}
    index = 0
    for name, turns in PASSAGES.items():
        end = index + len(turns)
        sections[name] = narration[index:end]
        index = end
    return sections, narration[index:]


def missing_actions(data):
    season = data["achievementSeasonId"]
    progress = data.get("seasonalAchievements", {}).get(season, {})
    missing = [name for species, name in ((CRAWLER, "갈대등벌레 (9,6)"), (SLIME, "슬라임 (10,3)"))
               if not has_completed_species_hunt(data, species)]
    for skill, name in ((ATTACK, "일반 공격"), (CUT, "롱소드 베기")):
        if progress.get(f"season-skill-use-{season}-{skill}-1", {}).get("completedAt") is None:
            missing.append(name)
    return " · ".join(missing)


def instruction(data, stop):
    skills = data.get(SKILLS, {})
    cards = data.get("skillCards", {})
    needs_jelly = DISSECTION not in skills and DISSECTION_CARD not in cards and not data.get(MATERIALS, {}).get(JELLY)
    if stop in HUNTS:
        target = "갈대등벌레" if stop == Stop.CRAWLER else "슬라임"
        technique = "일반 공격을" if stop == Stop.CRAWLER else "공격 메뉴에서 베기를"
        if has_completed_species_hunt(data, HUNTS[stop]):
            if stop == Stop.SLIME and needs_jelly:
                return ("슬라임 첫 사냥 완료. 해부 수업에 필요한 단백질젤리가 아직 없습니다. "
                        "필드에서 주변 슬라임을 더 사냥해 1개를 구하세요."), "젤리 없이 출발"
            return f"{target} 첫 사냥 완료.", "다음 길목으로"
        return f"주변의 {target} 상대하기 · {technique} 써 보세요. 첫 처치와 첫 기술 사용은 각각 1 SP입니다.", "사냥 미루기"
    if stop == Stop.ROAD:
        remaining = missing_actions(data)
        hint = f"첫 사냥과 기술 사용으로 SP를 모으세요. {remaining}." if remaining else "첫 사냥과 기술 사용 완료."
        if needs_jelly:
            hint += " 해부 수업용 단백질젤리 1개가 필요하면 출발 전 슬라임을 사냥하세요."
        return f"{hint} 초원 북문으로 가세요.", "이슬온으로 출발"
    if stop == Stop.TRAINING:
        if DISSECTION in skills:
            return "몬스터 해부를 배웠습니다. 남은 SP는 문해와 몬스터 생태에 쓸 수 있습니다.", "수업 마치기"
        if DISSECTION_CARD in cards:
            return "보관함에서 몬스터 해부 카드를 사용하세요. 문해 1이 필요합니다.", "카드 사용 미루기"
        if not data.get(MATERIALS, {}).get(JELLY):
            return "초원 슬라임에게서 단백질젤리 한 개를 구해 길드의 리네에게 전달하세요.", "수업은 다음에"
        return "길드에서 리네의 해부 수업을 수락하고 젤리 한 개를 전달한 뒤 보관함의 카드를 사용하세요.", "수업은 다음에"
    if stop == Stop.STUDY:
        if skills.get(LORE, 0) >= 1:
            return "이제 몬스터의 체력 상태를 두 단계로 살필 수 있습니다.", "초원으로 돌아가기"
        if LORE in skills:
            return "몬스터 생태를 1레벨로 키우세요. 0레벨은 체력이 보이지 않습니다.", "성장은 다음에"
        action = "보관함에서 카드를 사용하세요." if LORE_CARD in cards else "서점에서 몬스터 생태 카드를 사고 보관함에서 사용하세요."
        return f"문해 {skills.get(LITERACY, 0)}/3 · 문해 1→3에 3 SP, 몬스터 생태 0→1에 1 SP. {action}", "나중에 배우기"
    if stop == Stop.HUNT:
        if has_completed_species_hunt(data, RABBIT):
            return "들토끼 첫 사냥 완료. 전리품을 확인하세요.", "수레로 돌아가기"
        return "들토끼를 직접 선택해 사냥하세요. 첫 처치로 1 SP를 얻습니다.", "사냥 미루기"
    if stop == Stop.GROW:
        if skills.get(DISSECTION, 0) >= 1:
            return "몬스터 해부 숙련으로 들토끼 섬유 회수 확률이 높아졌습니다.", "결계탑으로"
        return "몬스터 해부를 1레벨로 키우면 다음 들토끼 사냥부터 섬유 회수 확률이 높아집니다.", "결계탑으로"
    return {
        Stop.START: ("첫 짐을 이슬온까지 호위한다.", "앞길 맡기"),
        Stop.DELIVERY: ("이슬온 남문에서 첫 짐을 넘긴다.", f"짐 인계 · 말하기 실습 · 호위비 {FEE} P 받기"),
        Stop.PAYMENT: (f"이슬온까지 호위 완료 · 중간 정산 +{FEE} P", "정산 확인"),
        Stop.JELLY: ("젤리 한 개는 수업에 남겨 둔다.", "길드로"),
        Stop.GUILD: ("길드에서 리네에게 해부를 배운다.", "리네 만나기"),
        Stop.LESSON: ("리네의 수업을 마쳤다.", "길드 나서기"),
        Stop.DETOUR: ("서점에 들른다.", "서점으로"),
        Stop.SHOP: ("장화 대신 몬스터 생태를 배운다.", "서점 둘러보기"),
        Stop.RABBIT: ("이슬온 남문으로 나가 들토끼 곁에서 수레를 세운다.", "사냥 준비"),
        Stop.RETURN: ("기다려 준 카일에게 돌아간다.", "수레에 합류"),
    }[stop]


def project(data, progress, result, sections):
    stop = Stop(progress[STOP])
    objective, label = instruction(data, stop)
    result.pop("fieldStage", None)
    result.update(firstEscort=True, stepId=stop.value, requestId=f'{result["requestId"]}:{stop}',
                  objective=objective, label=label, region=None)
    result["fieldPractice"] = stop in PRACTICE
    result["escortLearning"] = stop in LEARNING
    if result["fieldPractice"] or stop == Stop.ROAD:
        result["objective"] += f' (보유 {data.get("sp", 0)} SP)'
    if stop in HUNTS and has_completed_species_hunt(data, HUNTS[stop]):
        return []
    if stop in DESTINATIONS:
        name, x, y = DESTINATIONS[stop]
        result["region"] = dict(position=dict(mapId=name, column=x, row=y), label=objective)
        if data.get("lastMapId") != name or data.get("position") != dict(column=x, row=y):
            return []
    if stop == Stop.GUILD and (not progress.get("asked") or not data.get(MATERIALS, {}).get(JELLY)):
        return []
    if stop == Stop.ROAD and not progress.get("visitShop"):
        return []
    return sections.get(stop, [])


def should_visit(stop, data, progress):
    skills = data.get(SKILLS, {})
    cards = data.get("skillCards", {})
    if stop in HUNTS:
        return not has_completed_species_hunt(data, HUNTS[stop])
    if stop == Stop.JELLY:
        return bool(data.get(MATERIALS, {}).get(JELLY)) and DISSECTION not in skills and DISSECTION_CARD not in cards
    if stop == Stop.GUILD:
        return DISSECTION not in skills and DISSECTION_CARD not in cards
    if stop == Stop.TRAINING:
        return DISSECTION not in skills
    if stop == Stop.LESSON:
        return DISSECTION in skills and data.get("guildTraining", {}).get("completedAt") is not None and progress.get("asked")
    if stop in (Stop.DETOUR, Stop.SHOP):
        return progress.get("visitShop") and LORE not in skills and LORE_CARD not in cards
    if stop == Stop.STUDY:
        return not skills.get(LORE)
    if stop == Stop.RETURN:
        return progress.get("boots") and progress.get(NEW_HUNT) and has_completed_species_hunt(data, RABBIT)
    if stop == Stop.GROW:
        return DISSECTION in skills and has_completed_species_hunt(data, RABBIT)
    return True


def teach(data: dict, skill: str, recipient: str | None = None) -> bool:
    """첫 수업은 SP를 쓰지 않는다. 기존 숙련도와 성장 기준은 보존한다."""
    lesson = (recipient, SCENE, swordplay.CUT) if skill == CUT else None
    return grant_skill(data, skill, 1, lesson=lesson)


def equip_training_sword(db, player, request_id, now):
    """호위 저장 트랜잭션에서 빈 손에만 지급품을 장착한다. 처분한 검은 재지급하지 않는다."""
    if LOADOUT not in player["data"]:
        refresh(db, player)
    if MAIN_HAND in player["data"][LOADOUT][SLOTS]:
        return
    item = db.execute(
        """SELECT id, state_version FROM game.equipment_instances
           WHERE owner_player_id=%s AND origin_contract_id=%s AND retired_at IS NULL
             AND reservation_id IS NULL AND equipped_slot IS NULL AND current_durability > 0
           FOR UPDATE""",
        (player["id"], STARTER_SOURCE + str(player["id"])),
    ).fetchone()
    if item:
        command = SimpleNamespace(instanceId=item["id"], expectedInstanceVersion=item["state_version"],
                                  slot=MAIN_HAND, requestId=request_id)
        equip(db, player, command, now)


def confirm(data, projected, body, recipient) -> bool:
    """위치 확인 뒤 진행하고 새 검술 슬롯에 맞춰 지급품 장착이 필요한지 반환한다."""
    progress = data[PLAYBACK][PROGRESS]
    stop = Stop(progress[STOP])
    require(body.stepRequestId == projected["requestId"], rule_codes.STALE_STATE, "호위 진행을 다시 확인하세요.")
    require(body.action == COMMAND + stop, rule_codes.INVALID_ACTION, "현재 호위 단계를 확인하세요.")
    if stop == Stop.START:
        progress["visitShop"] = LORE not in data.get(SKILLS, {}) and LORE_CARD not in data.get("skillCards", {})
    elif stop == Stop.DELIVERY:
        require(RECEIPT not in data, rule_codes.STALE_STATE, "이미 정산한 구간입니다.")
        data[COINS] = apply_currency_reward(data[COINS], FEE)
        data[RECEIPT] = dict(amount=FEE, requestId=str(body.requestId))
    elif stop == Stop.JELLY:
        progress["asked"] = True
    elif stop == Stop.SHOP:
        progress["boots"] = True
    elif stop == Stop.RABBIT:
        progress[NEW_HUNT] = not has_completed_species_hunt(data, RABBIT)
    learned_sword = False
    for following in ORDER[ORDER.index(stop) + 1:]:
        # 이미 사냥한 몬스터의 길목을 건너뛰어도 수업은 한 번 받는다.
        if following == Stop.SLIME and teach(data, CUT, recipient):
            health = player_health(data)
            apply_healing(data, health, health.maximum_hp)
            slots = data.setdefault(BATTLE_SKILL_LOADOUT, [])
            action_slots = data.get(BATTLE_ACTION_LOADOUT)
            if action_slots is None:
                from app.postgres_game_tactics import available_battle_actions, inherited_slots
                action_slots = inherited_slots(data, available_battle_actions(data))
            occupied = slots if action_slots is None else action_slots
            if len(occupied) < catalog()[SKILL_INDEX][LOADOUT_LIMIT]:
                if action_slots is not None:
                    action_slots.append(swordplay.CUT)
                    data[BATTLE_ACTION_LOADOUT] = action_slots
                if CUT not in slots:
                    slots.append(CUT)
                learned_sword = True
        if following == Stop.PAYMENT:
            teach(data, SPEAKING)
        if should_visit(following, data, progress):
            progress[STOP] = following
            break
    else:
        del data[PLAYBACK][PROGRESS]
    return learned_sword
