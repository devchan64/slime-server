"""대여 계약의 전투 시작 및 종료를 전투 명령과 같은 트랜잭션으로 처리한다."""
from app.domain.story_regions import WORLD_SOURCE
from app.domain.vitality import maximum_health
from app import rule_codes
from app.domain import game_states, world_drops, swordplay

from psycopg.types.json import Jsonb

from app.postgres_game_combat import player_stats
from app import story_companions as companions
from app.rule_errors import require, RuleError
from app.domain.battle_stats import HP, HP_OFFSET
from slime_engine.health import battle_health, exact_health
from slime_engine.spawn import select_battle_positions
from app.domain.player_precision import read_attribute_hundredths
from app.domain.health_precision import read_health_hundredths, write_health_hundredths


PATTERN_RULES = "rules"


def current_pattern(data):
    """폐기 액션이 섞인 패턴은 원본을 보존하고 새 전투에서는 기본 전술로 대체한다."""
    from app.postgres_game_tactics import ACTION_ID, AUTOMATIC_PATTERN, AutomaticBattlePattern
    pattern = data.get(AUTOMATIC_PATTERN)
    if not pattern or any(rule.get(ACTION_ID) in swordplay.REPLACEMENTS for rule in pattern[PATTERN_RULES]):
        return None
    return AutomaticBattlePattern.model_validate(pattern).model_dump()


def deploy(db, player, battle, now, fields, *, story_power=0):
    from app.postgres_game_movement import fit_spawns
    deploy_party(db, player, battle, now, fields)
    companions.restore_party(battle, creating=True, story_power=story_power)
    fit_spawns(battle)


def deploy_party(db, player, battle, now, fields):
    from app.postgres_game_tactics import AUTOMATIC_PATTERN, capture_tactics, equip_guild_novice

    data = player["data"]
    hero = battle["units"][0]
    hero["equipment"] = data.get("equipmentLoadout") or {"slots": {}}
    hero["maxHp"] = maximum_health(read_attribute_hundredths(data, "body"))
    hero[HP_OFFSET] = battle_health(read_health_hundredths(data)).offset
    # 외형 출처는 동행자 AI나 스토리 권한을 부여하지 않는다.
    if WORLD_SOURCE in data:
        hero[WORLD_SOURCE] = data[WORLD_SOURCE]
    capture_tactics(hero, data)
    # 이전 자동 패턴은 보존하되 다시 선택하기 전에는 기본 전술을 쓴다.
    pattern = current_pattern(data)
    if pattern:
        hero[AUTOMATIC_PATTERN] = pattern
    if not data.get("borrowedPartyLoanIds"):
        return
    from app.loan_formation import NOVICE, project_formation

    selected, excluded = project_formation(db, player, now, fields)
    if battle.get("storySceneId"):
        slots = companions.MAX_ALLIES - 1 - companions.reserved_slots(battle)
        require(len(selected) <= slots, companions.FORMATION_ERROR, "스토리 동행자를 포함해 네 명까지 출전할 수 있습니다.")
    battle["excludedSupporters"] = excluded
    if not selected:
        return
    from app.application.party_rewards import reward_snapshot

    battle["partyRewardSnapshot"] = reward_snapshot(battle, [r[0] for r in selected]).model_dump(mode="json")
    hero, *enemies = battle["units"]
    hero["name"] = player["data"]["name"]
    try:
        positions = select_battle_positions(battle["battlefield"], 1 + len(selected), len(enemies))
    except ValueError as error:
        raise RuleError(rule_codes.PARTY_FORMATION_INVALID, "전투 시작 칸과 편성 인원을 확인하세요.") from error
    hero["position"] = positions["ally"][0]
    for unit, pos in zip(enemies, positions["enemy"], strict=True):
        unit["position"] = pos
    allies = []
    for (loan, health, member), pos in zip(selected, positions["ally"][1:], strict=True):
        equipment = loan["equipment_state"] or loan["snapshot"].get(
            "equipmentLoadout", {"version": 1, "slots": {}}
        )
        stats = dict(loan["snapshot"], equipmentLoadout=equipment)
        attack, defense = player_stats(stats)
        initial = battle_health(read_health_hundredths(health))
        owner = game_states.LOAN_UNIT_PREFIX + loan["id"]
        allies.append(
            dict(
                id=owner,
                owner=owner,
                side="ally",
                name=member["name"],
                sourceKind=member["sourceKind"],
                position=pos,
                hp=initial.displayed,
                hpOffset=initial.offset,
                maxHp=maximum_health(read_attribute_hundredths(stats, "body")),
                automaticPattern=current_pattern(stats),
                attack=attack,
                defense=defense,
                range=[1, 1],
                equipment=equipment,
                baseStats=dict(
                    attributes=stats["attributes"],
                    skills=stats.get("skills", {}),
                    **{
                        k: stats[k]
                        for k in ("attributePrecisionPolicyVersion", "attributeFractionHundredths")
                        if k in stats
                    },
                ),
            )
        )
        if WORLD_SOURCE in stats:
            allies[-1][WORLD_SOURCE] = stats[WORLD_SOURCE]
        capture_tactics(allies[-1], stats)
        if loan["source_player_id"] == NOVICE and member["sourceKind"] == game_states.LOAN_GUILD:
            equip_guild_novice(allies[-1])
        health = dict(health, battleId=battle["id"], mode=game_states.PLAYER_IN_BATTLE, version=health.get("version", 0) + 1)
        for key in ("fieldRestStartedAt", "fieldRestSettledAt"):
            health.pop(key, None)
        changed = db.execute(
            """UPDATE game.player_loans SET health_state=%s WHERE id=%s AND borrower_account_id=%s
            AND expires_at>%s AND health_state->>'battleId' IS NULL""",
            (Jsonb(health), loan["id"], player["id"], now),
        )
        require(changed.rowcount == 1, rule_codes.STATE_CHANGED, "대여 계약이 변경되었습니다.")
    if world_drops.SNAPSHOT in battle:
        participants = [(player["id"], player["id"], data)]
        participants.extend((ally["id"], loan["source_player_id"], loan["snapshot"])
                            for ally, (loan, _, _) in zip(allies, selected, strict=True))
        world_drops.freeze(battle, battle[world_drops.SNAPSHOT][world_drops.POLICY], participants)
    battle["units"] = [hero, *allies, *enemies]


def settle_support(db, player, battle, now):
    for unit in battle["units"]:
        if unit["side"] != game_states.ALLY_SIDE or unit["id"] == player["id"]:
            continue
        if companions.is_companion(unit, battle):
            continue
        require(
            unit.get("owner") == unit["id"] and unit["id"].startswith(game_states.LOAN_UNIT_PREFIX),
            rule_codes.INVALID_BATTLE,
            "대여 소유자를 확인하세요.",
        )
        lid = unit["id"].removeprefix(game_states.LOAN_UNIT_PREFIX)
        row = db.execute(
            """SELECT health_state FROM game.player_loans WHERE id=%s AND borrower_account_id=%s
            AND health_state->>'battleId'=%s FOR UPDATE""",
            (lid, player["id"], battle["id"]),
        ).fetchone()
        require(row, rule_codes.INVALID_BATTLE, "대여 계약과 전투가 일치하지 않습니다.")
        health = row["health_state"]
        exact = exact_health(unit[HP], unit[HP_OFFSET])
        write_health_hundredths(health, exact, maximum_health(read_attribute_hundredths(health, "body")))
        health.update(
            battleId=None,
            mode=game_states.PLAYER_FIELD,
            version=health["version"] + 1,
            healthRecoveryPending=not exact,
            healthBattleEndedAt=now,
            lastSettledBattleId=battle["id"],
        )
        db.execute(
            "UPDATE game.player_loans SET health_state=%s,equipment_state=%s WHERE id=%s",
            (Jsonb(health), Jsonb(unit["equipment"]), lid),
        )
