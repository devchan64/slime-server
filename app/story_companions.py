"""가람편 동행자는 계정이나 대여 계약 없이 해당 조우에만 참가한다."""
from app import story_codes as codes
from app import rule_codes
from copy import deepcopy

from slime_engine.battle_routes import occupied_cells
from slime_engine.geometry import BLOCKED, point
from slime_engine.spawn import SPAWNS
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
MAX_ALLIES = 4
MAX_AP = 6
FORMATION_ERROR = rule_codes.PARTY_FORMATION_INVALID
PROFILES = {
    RAON: ("라온", "Raon", DEFENDER, 10),
    MIRE: ("미레", "Mire", ATTACKER, 16),
    "tessa": ("테사", "Tessa", ATTACKER, 16),
    "seon": ("세온", "Seon", COMBATANT, 14),
    "doyun": ("도윤", "Doyun", COMBATANT, 10),
}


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


def party_summary(scene):
    return [dict(id=key, nameTranslations=dict(ko=PROFILES[key][0], en=PROFILES[key][1]),
                 role=PROFILES[key][2]) for key in encounter_party(scene)]


def companion_unit(key, position, role):
    from app.combat_stats import player_stats
    from app.postgres_game_tactics import capture_tactics

    ko, en, _, hp = PROFILES[key]
    stats = dict(attributes=dict(body=1, intellect=1, spirit=1),
                 skills=dict(physical_activity=1, longsword_technique=1))
    if key == RAON and role == DEFENDER:
        stats["skills"][ESCORT] = 7
        stats["battleSkillLoadout"] = [ESCORT]
    attack, defense = player_stats(stats)
    unit = dict(id=PREFIX + key, side=ALLY, name=ko, nameTranslations=dict(ko=ko, en=en),
                owner=None, automaticPlay=True, storyCompanion=key, storyCombatRole=role,
                position=position, hp=hp, maxHp=hp, attack=attack, defense=defense,
                range=[1, 1], equipment=dict(slots={}))
    capture_tactics(unit, stats)
    unit.update(ap=MAX_AP, maxAp=MAX_AP)
    return unit


def display_fields(unit):
    """역할을 기록하기 전의 라온은 방어 전용으로 표시한다."""
    key = unit["storyCompanion"]
    if key not in PROFILES:
        return {}
    ko, en, _, _ = PROFILES[key]
    return dict(storyCompanion=key, nameTranslations=unit.get("nameTranslations") or dict(ko=ko, en=en),
                storyCombatRole=unit.get("storyCombatRole") or (GUARD_ONLY if key == RAON else COMBATANT))


def restore_party(battle, *, creating=False):
    """기존 행동 인덱스와 전투 불능 상태를 보존한다. 남는 시작 칸이 없으면 진행 중 전투는 유지한다."""
    scene = battle.get("storySceneId")
    if not scene or not scene.startswith("CS-GARAM-") or battle.get("status") != ACTIVE or battle.get("storyPartyResolved"):
        return
    units = battle["units"]
    present = set()
    for unit in units:
        key = unit.get("storyCompanion") or unit["id"].removeprefix(PREFIX)
        if unit["side"] != ALLY or key not in PROFILES or unit["id"] != PREFIX + key:
            continue
        present.add(key)
        unit.update(display_fields(dict(unit, storyCompanion=key)))
        role = unit["storyCombatRole"]
        for field, value in companion_unit(key, unit["position"], role).items():
            unit.setdefault(field, value)
        unit.update(owner=None, automaticPlay=True)
    board = battle["battlefield"]
    for key in encounter_party(scene):
        if key in present:
            continue
        taken = occupied_cells(board, board.get(BLOCKED, []), units)
        position = next((pos for pos in board.get(SPAWNS[ALLY], []) if point(pos) not in taken), None)
        if not position or sum(u["side"] == ALLY for u in units) >= MAX_ALLIES:
            require(not creating, FORMATION_ERROR, "동행자의 시작 칸을 확인하세요.")
            break
        units.append(companion_unit(key, position, PROFILES[key][2]))
        present.add(key)
    battle["storyPartyResolved"] = True


def projected_battle(battle):
    if battle.get("storySceneId") and not battle.get("storyPartyResolved") and battle.get("status") == ACTIVE:
        battle = deepcopy(battle)
        restore_party(battle)
    return battle
