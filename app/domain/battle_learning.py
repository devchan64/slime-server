"""전투 복기 후보는 참가자별로 보관한다. 공개 관전 기록과 난수 상태는 읽거나 바꾸지 않는다."""
from slime_engine.geometry import grid_distance, point
from slime_engine.spawn import SIDE

from app.domain import common_actions, game_states, swordplay
from app.domain.action_learning import OPPORTUNITIES
from app.domain.battle_footprint import ID, POSITION, UNITS
from app.domain.battle_stats import HP
from app.domain.skill_loadout import ActionSource, LEARNED_ACTIONS, RULE_VERSION

REVIEWS = "battleLearning"
ELIGIBLE = "eligible"
EARNED = "earned"
TURN = "turnId"
FIRST = "first"
WAITING = "waiting"
CURRENT = "current"
HIT = "hit"
STILL = "still"
DEFLECTED = "deflected"
ALLY_HIT = "allyHit"
NEAR_ALLY = "nearAlly"
ADVANCED = "advanced"
GUARDED = "guarded"
ORIGIN = "origin"
PATH = "path"
HUNT = "hunting_strike"
AMBUSH = "hunting_ambush"
PROTECT = "escort_protect"
RALLY = "escort_rally_guard"
SUPPORTED = frozenset((
    HUNT, AMBUSH, PROTECT, RALLY, common_actions.BODY_CHECK, common_actions.CHARGE,
    common_actions.CROUCH, common_actions.RETREAT, swordplay.CUT, swordplay.SWORD_GUARD,
    swordplay.RETURN_WIND,
))


def begin(battle: dict, player_id: str, data: dict, lessons) -> None:
    """정상 필드 조우의 참가자만 등록한다. 자격과 이미 배운 동작은 조우 시점에 고정한다."""
    eligible = [
        key for key, rule in lessons.rules.items()
        if key in SUPPORTED and ActionSource.BATTLE in rule.routes
        and key not in data[LEARNED_ACTIONS] and lessons.eligible(data, key)
    ]
    if eligible:
        battle.setdefault(REVIEWS, {})[player_id] = {
            ELIGIBLE: eligible, EARNED: [], RULE_VERSION: lessons.version,
            FIRST: True, WAITING: {}, CURRENT: {},
        }


def _earn(state: dict, key: str) -> None:
    if key in state[ELIGIBLE] and key not in state[EARNED]:
        state[EARNED].append(key)


def start_action(battle: dict, actor: dict) -> None:
    """다른 파티원의 턴은 자신의 반격 기회를 소모하지 않는다."""
    if REVIEWS not in battle:
        return
    state = battle[REVIEWS].get(actor[ID])
    if state is None or state.get(TURN) == battle[TURN]:
        return
    state[TURN] = battle[TURN]
    state[CURRENT] = state[WAITING]
    state[WAITING] = {}
    state.pop(GUARDED, None)


def finish_action(battle: dict, actor: dict, kind: str, action_id: str | None, movement: dict | None) -> None:
    if REVIEWS not in battle:
        return
    state = battle[REVIEWS].get(actor[ID])
    if state is None:
        return
    # 참가자 전원이 적보다 먼저 움직인다. 아무 행동 없이 기다린 턴은 매복 기회를 소모하지 않는다.
    if kind != game_states.ACTION_END_TURN:
        state[FIRST] = False
    if kind == game_states.ACTION_SKILL and action_id in swordplay.GUARDS:
        state[GUARDED] = True
    if not movement:
        return
    current = state[CURRENT]
    current.pop(STILL, None)
    current.pop(ADVANCED, None)
    if kind != game_states.ACTION_MOVE or not movement.get(PATH):
        return
    start = movement[ORIGIN]
    enemies = [u for u in battle[UNITS] if u[SIDE] != actor[SIDE] and u[HP] > 0]
    if (any(grid_distance(start, u[POSITION]) == 1 for u in enemies)
            and all(grid_distance(actor[POSITION], u[POSITION]) >= 2 for u in enemies)):
        _earn(state, common_actions.RETREAT)
    if len(movement[PATH]) == 1:
        current[ADVANCED] = start


def _remember(window: dict, field: str, attacker: str) -> None:
    attackers = window.setdefault(field, [])
    if attacker not in attackers:
        attackers.append(attacker)


def record_hit(battle: dict, source: dict, target: dict, *, basic: bool, melee: bool, reduced: bool, action_id: str | None = None) -> None:
    """실제 체력이 감소한 직후에 호출한다. 반격의 주체와 피해를 입은 대상을 구분한다."""
    if REVIEWS not in battle or source[SIDE] == target[SIDE]:
        return
    states = battle[REVIEWS]
    adjacent = grid_distance(source[POSITION], target[POSITION]) == 1
    if source[SIDE] == game_states.ALLY_SIDE:
        actor_state = states.get(source[ID])
        if actor_state and basic:
            _basic_hit(actor_state, target, adjacent)
        if (actor_state and action_id == swordplay.CUT and adjacent
                and target[ID] in actor_state[CURRENT].get(DEFLECTED, ())):
            _earn(actor_state, swordplay.RETURN_WIND)
        return
    for ally in battle[UNITS]:
        state = states.get(ally[ID])
        if state is None or not ally[HP]:
            continue
        waiting = state[WAITING]
        if ally is not target:
            _remember(waiting, ALLY_HIT, source[ID])
            distance = grid_distance(ally[POSITION], target[POSITION])
            if distance == 1:
                _remember(waiting, NEAR_ALLY, source[ID])
            if reduced and distance <= 2 and state.get(GUARDED):
                _earn(state, RALLY)
            continue
        if adjacent:
            _remember(waiting, HIT, source[ID])
            _remember(waiting, STILL, source[ID])
        guard = target.get(swordplay.ACTIVE_GUARD)
        if reduced and guard == swordplay.SWORD_GUARD:
            _remember(waiting, DEFLECTED, source[ID])
        if reduced and guard == swordplay.BODY_GUARD and adjacent and melee:
            _earn(state, common_actions.CROUCH)
            if swordplay.armed(target):
                _earn(state, swordplay.CUT)
                _earn(state, swordplay.SWORD_GUARD)


def _basic_hit(state: dict, target: dict, adjacent: bool) -> None:
    window = state[CURRENT]
    enemy = target[ID]
    if state[FIRST] and enemy in window.get(ALLY_HIT, ()):
        _earn(state, AMBUSH)
    for condition, action in ((HIT, HUNT), (STILL, common_actions.BODY_CHECK),
                              (NEAR_ALLY, PROTECT)):
        if enemy in window.get(condition, ()):
            _earn(state, action)
    origin = window.get(ADVANCED)
    if adjacent and origin and grid_distance(origin, target[POSITION]) == 2:
        if any(a == b for a, b in zip(point(origin), point(target[POSITION]))):
            _earn(state, common_actions.CHARGE)


def settle(battle: dict, pid: str, data: dict, lessons) -> None:
    """정산 트랜잭션에서 전투 한 건에 선택 기회 하나를 등록한다. 사본 버전이 다르면 지급하지 않는다."""
    state = battle.get(REVIEWS, {}).get(pid)
    # 선택 후 재정산해도 나머지 동작으로 같은 조우의 선택권을 다시 만들지 않는다.
    if not state or state[RULE_VERSION] != lessons.version or battle[ID] in data.get(OPPORTUNITIES, {}):
        return
    choices = [key for key in state[EARNED] if key in state[ELIGIBLE]
               and key not in data[LEARNED_ACTIONS] and lessons.eligible(data, key)]
    if choices:
        lessons.offer(data, pid, ActionSource.BATTLE, battle[ID], choices)
