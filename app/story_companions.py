"""스토리 동행자는 계정이나 대여 계약 없이 해당 조우에만 참가한다."""
from app import story_codes as codes
from app import rule_codes
from copy import deepcopy

from slime_engine.battle_routes import occupied_cells
from slime_engine.geometry import BLOCKED, point, grid_distance
from app.domain.action_points import AP, MAX_AP as MAXIMUM_AP
from app.domain.battle_footprint import POSITION
from app.domain.game_states import ENEMY_SIDE
from slime_engine.spawn import SPAWNS, SIDE
from app.rule_errors import require

ALLY = "ally"
ACTIVE = "ACTIVE"
PREFIX = "story:"
BATTLE = codes.BATTLE
FIXED_ONLY = "fixedOnly"
REAR_GUARD = "fixedRearGuard"
LEAVE_FIXED = "leaveFixedBehind"
RAON = "raon"
MIRE = "mire"
DEFENDER = "defender"
ATTACKER = "attacker"
GUARD_ONLY = "guardOnly"
COMBATANT = "combatant"
ESCORT = "escort_tactics"
STORY_STEP_ID = "storyStepId"
# 이탈한 동료도 지원 슬롯을 점유한다. 전투에 직접 참가하는 명단에서만 제외한다.
RESERVED_COMPANIONS = {
    ("CS-GARAM-SC0246", "side"): frozenset({MIRE}),
    ("CS-GARAM-SC0281", "guard"): frozenset({RAON}),
    ("CS-GARAM-SC0282", "guard"): frozenset({RAON}),
    ("CS-GARAM-SC0328", "guard"): frozenset({RAON}),
    ("CS-GARAM-SC0341", "fight"): frozenset({RAON}),
}
ROSTER = "storyBattleRoster"
MEMBER = "storyCompanion"
ROLE = "storyCombatRole"
FORMATION = "formations"
PROFILES_KEY = "companions"
MEMBER_ID, JOB, HEALTH = "id", "role", "hp"
TRANSLATIONS = "nameTranslations"
MAX_ALLIES = 4
MAX_AP = 6
OPENING_APPROACH_AP = 2
RECOMMENDED_POWER = "recommendedPower"
GROWTH_START = 165
GROWTH_INTERVAL = 25
MAX_GROWTH = 5
FORMATION_ERROR = rule_codes.PARTY_FORMATION_INVALID
PROFILES = {
    RAON: ("라온", "Raon", DEFENDER, 10),
    MIRE: ("미레", "Mire", ATTACKER, 16),
    "tessa": ("테사", "Tessa", ATTACKER, 16),
    "seon": ("세온", "Seon", COMBATANT, 14),
    "doyun": ("카일", "Kyle", COMBATANT, 10),
}


def roster_for_join(pack, join_id, party):
    """편성 ID는 합류 장면에서만 결정한다. 대본의 표시 이름을 행동 키로 쓰지 않는다."""
    members = pack.get(FORMATION, {}).get(join_id, [])
    require(len(members) == len(party) < MAX_ALLIES and len(set(members)) == len(members),
            FORMATION_ERROR, "동행자 수와 중복을 확인하세요.")
    roster = []
    for key in members:
        profile = pack.get(PROFILES_KEY, {}).get(key)
        require(profile and profile.get(JOB) in (DEFENDER, ATTACKER, COMBATANT)
                and type(profile.get(HEALTH)) is int and profile[HEALTH] > 0,
                FORMATION_ERROR, "동행자의 전투 역할과 체력을 확인하세요.")
        roster.append(dict(id=key, role=profile[JOB], hp=profile[HEALTH],
                           nameTranslations=dict(ko=profile["ko"], en=profile["en"])))
    return roster


def reserved_slots(battle):
    """대여 동료를 넣기 전에 확정 명단의 자리를 확보한다. 가람의 후방 대기는 유지한다."""
    if ROSTER in battle:
        return len(battle[ROSTER])
    return len(encounter_party(battle["storySceneId"]))


def is_companion(unit, battle):
    key = unit.get(MEMBER)
    return bool(key and unit["id"] == PREFIX + key and
                (any(row[MEMBER_ID] == key for row in battle[ROSTER]) if ROSTER in battle else key in PROFILES))


def encounter_party(scene):
    """저장된 동행 정보가 없어도 발행본의 장면 연결 순서로 합류와 해산을 복원한다."""
    from app.story_playback import release

    document, graphs = release()
    party = []
    # load_release는 opening부터 nextScene 순서대로 검증한 그래프를 반환한다.
    for key, graph in graphs.items():
        bindings = document["scenes"][key].get("bindings", {})
        confirmations = bindings.get("confirmations", {})
        for step in graph.steps.values():
            if key == scene and step["op"] == BATTLE:
                policy = bindings.get("battleParty", {}).get(step["id"])
                if policy in (REAR_GUARD, LEAVE_FIXED):
                    return []
                return party[:1] if policy == FIXED_ONLY else party
            members = confirmations.get(step["id"], {}).get("party")
            if members:
                party = list(members)
        if key == scene:
            return []
        if bindings.get("releasePartyOnComplete"):
            party = []
    return []


def active_companions(scene, step_id):
    """전투 안내와 신규 배치에서 같은 명단을 사용한다. 구저장은 기존 편성을 지킨다."""
    reserved = RESERVED_COMPANIONS.get((scene, step_id), ())
    return [key for key in encounter_party(scene) if key not in reserved]


def party_summary(scene, step_id=None):
    return [dict(id=key, nameTranslations=dict(ko=PROFILES[key][0], en=PROFILES[key][1]),
                 role=PROFILES[key][2]) for key in active_companions(scene, step_id)]


def growth_level(story_power):
    """권장 전투력으로만 성장시켜 저성장 주인공에게도 같은 지원을 제공한다."""
    return min(MAX_GROWTH, max(0, 1 + (story_power - GROWTH_START) // GROWTH_INTERVAL))


def companion_unit(key, position, role, *, level=0, member=None):
    from app.combat_stats import player_stats
    from app.postgres_game_tactics import capture_tactics

    if member is None:
        ko, en, _, hp = PROFILES[key]
    else:
        names = member[TRANSLATIONS]
        ko, en, hp = names["ko"], names["en"], member[HEALTH]
    stats = dict(attributes=dict(body=1, intellect=1, spirit=1),
                 skills=dict(physical_activity=1, longsword_technique=1))
    if role == DEFENDER:
        stats["skills"][ESCORT] = 7
        stats["battleSkillLoadout"] = [ESCORT]
    attack, defense = player_stats(stats)
    # 기존 저장 전투는 기본값으로 복원한다. 성장 수치는 새 전투 생성 시 한 번만 반영한다.
    defender = role == DEFENDER
    hp += level * (3 if defender else 2)
    attack += level if defender else level + level // 2
    defense += level + (level // 2 if defender else 0)
    action_points = MAX_AP + min(level, 3) + (2 if level and role == ATTACKER else 0)
    unit = dict(id=PREFIX + key, side=ALLY, name=ko, nameTranslations=dict(ko=ko, en=en),
                owner=None, automaticPlay=True, storyCompanion=key, storyCombatRole=role,
                position=position, hp=hp, maxHp=hp, attack=attack, defense=defense,
                range=[1, 1], equipment=dict(slots={}))
    capture_tactics(unit, stats)
    unit.update(ap=action_points, maxAp=action_points)
    return unit


def display_fields(unit):
    """역할을 기록하기 전의 라온은 방어 전용으로 표시한다."""
    key = unit["storyCompanion"]
    if unit.get(ROLE) and unit.get(TRANSLATIONS):
        return {MEMBER: key, ROLE: unit[ROLE], TRANSLATIONS: unit[TRANSLATIONS]}
    if key not in PROFILES:
        return {}
    ko, en, _, _ = PROFILES[key]
    return dict(storyCompanion=key, nameTranslations=unit.get("nameTranslations") or dict(ko=ko, en=en),
                storyCombatRole=unit.get("storyCombatRole") or (GUARD_ONLY if key == RAON else COMBATANT))


def formation_position(board, units, role, creating):
    """사용 가능한 아군 시작 칸 안에서 공격수는 전방, 호위는 주인공 곁을 우선한다."""
    taken = occupied_cells(board, board.get(BLOCKED, []), units)
    available = [pos for pos in board.get(SPAWNS[ALLY], []) if point(pos) not in taken]
    if not available or not creating:
        return next(iter(available), None)
    if role == DEFENDER:
        return min(available, key=lambda pos: grid_distance(pos, units[0][POSITION]))
    targets = [unit[POSITION] for unit in units if unit[SIDE] == ENEMY_SIDE]
    if role == ATTACKER and targets:
        return min(available, key=lambda pos: min(grid_distance(pos, target) for target in targets))
    return available[0]


def restore_party(battle, *, creating=False, story_power=0):
    """기존 행동 인덱스와 전투 불능 상태를 보존한다. 남는 시작 칸이 없으면 진행 중 전투는 유지한다."""
    scene = battle.get("storySceneId")
    if not scene or battle.get("status") != ACTIVE or battle.get("storyPartyResolved"):
        return
    if ROSTER not in battle and not scene.startswith("CS-GARAM-"):
        return
    units = battle["units"]
    roster = {row[MEMBER_ID]: row for row in battle.get(ROSTER, ())}
    present = set()
    for unit in units:
        key = unit.get("storyCompanion") or unit["id"].removeprefix(PREFIX)
        if unit["side"] != ALLY or key not in (roster if ROSTER in battle else PROFILES) or unit["id"] != PREFIX + key:
            continue
        present.add(key)
        unit.update(display_fields(dict(unit, storyCompanion=key)))
        role = unit["storyCombatRole"]
        for field, value in companion_unit(key, unit["position"], role, member=roster.get(key)).items():
            unit.setdefault(field, value)
        unit.update(owner=None, automaticPlay=True)
    board = battle["battlefield"]
    level = growth_level(story_power) if creating else 0
    members = roster if ROSTER in battle else active_companions(scene, battle.get(STORY_STEP_ID))
    for key in members:
        if key in present:
            continue
        role = roster[key][JOB] if key in roster else PROFILES[key][2]
        position = formation_position(board, units, role, creating)
        if not position or sum(u["side"] == ALLY for u in units) >= MAX_ALLIES:
            require(not creating, FORMATION_ERROR, "동행자의 시작 칸을 확인하세요.")
            break
        unit = companion_unit(key, position, role, level=level, member=roster.get(key))
        # 초반에는 이동 후에도 호위·공격 비용을 남긴다. 성장으로 확보한 행동력과 중첩하지 않는다.
        if creating and key in (RAON, MIRE):
            unit[AP] = unit[MAXIMUM_AP] = max(unit[AP], MAX_AP + OPENING_APPROACH_AP)
        units.append(unit)
        present.add(key)
    battle["storyPartyResolved"] = True


def projected_battle(battle):
    if battle.get("storySceneId") and not battle.get("storyPartyResolved") and battle.get("status") == ACTIVE:
        battle = deepcopy(battle)
        restore_party(battle)
    return battle
