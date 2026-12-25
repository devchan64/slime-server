"""공개 원장으로 구성하는 1인 필드 전투. 실행 중인 전투는 시작 시점의 수치를 사용한다."""

from app import story_companions as companions
from app.postgres_game_battle_view import add_client_fields
from app.postgres_game_movement import approach, move, surface, initialize_movement, preview
import secrets
from uuid import uuid4

from app.battle_damage import initialize_damage_random, roll_attack_damage
from app.map_asset_source import open_verified_map_read_snapshot, read_verified_map_source_document
from app.postgres_game_inventory import catalog
from app.postgres_game_monsters import equip_monster, decide
from app.postgres_game_tactics import GUILD_THRUST, guild_spear, skill_choice, execute_skill, exact_hp, hit_target, recover_ap, release_broken_links
from app.postgres_game_world import point, distance, field_visuals
from app.rule_errors import require
from slime_core.battle_spawn_positions import select_battle_positions
from slime_core.combat import resolve_hit_damage
from slime_core.health_precision import read_health_hundredths, write_health_hundredths
from slime_core.player_precision import read_attribute_hundredths

MOVE_ACTION = "MOVE"
FORMAT = "solo-field-1"
FIXED_SELECTION = "fixed"
BATTLEFIELD_PATH = "terrain/battlefields/{}.yaml"
WORLD_UNAVAILABLE = "WORLD_UNAVAILABLE"
DISPLAY_PROPERTIES = "sprite-display-properties.yaml"


def arena(field, identifier, *, fixed=False):
    """지정 전장에서는 지형과 배치물 표시 속성을 같은 잠금 스냅샷에서 가져온다."""
    visuals = {}
    with open_verified_map_read_snapshot() as snapshot:
        require(field["lock"] == snapshot[1], WORLD_UNAVAILABLE, "맵 잠금이 변경되었습니다.")
        raw = read_verified_map_source_document(BATTLEFIELD_PATH.format(identifier))["data"]
        if fixed:
            properties = read_verified_map_source_document(DISPLAY_PROPERTIES)["data"]
            visuals = field_visuals({}, raw, properties)
            visuals.update(name=raw.get("name", identifier), sourceMapId=field["name"], selection=FIXED_SELECTION)
    return dict(
        **visuals,
        id=identifier,
        columns=raw["columns"],
        rows=raw["rows"],
        **surface(raw),
        terrainMovementVersion=raw.get("terrainMovementVersion", 1),
        ramps=raw.get("ramps", []),
        **{key: [dict(column=x, row=y) for x, y in raw[key]] for key in ("allySpawns", "enemySpawns")},
    )


def player_stats(data):
    body = read_attribute_hundredths(data, "body")
    slots = data.get("equipmentLoadout", {}).get("slots", {})
    equipped = {k: v for k, v in slots.items() if v and v.get("currentDurability", 0) > 0}
    weapon = equipped.get("main_hand", {})
    skills = data.get("skills", {})
    support = skills.get("physical_activity", 0)
    if weapon.get("category") == "longsword":
        support = max(support, skills.get("longsword_technique", 0))
    attack = (1000 + 2 * body) * (100 + 5 * support) // 10000 + weapon.get("attackFlat", 0)
    defense = body // 100 + sum(v.get("defenseFlat", 0) for v in equipped.values())
    return attack, defense


def eligible(data, field):
    return (
        data.get("mode") == "FIELD"
        and not data.get("battleId")
        and not data.get("partyId")
        and not data.get("healthRecoveryPending")
        and not data.get("requiresStartSpawn")
        and not data.get("fieldRestStartedAt")
        and data.get("attributes", {}).get("body")
        and "hp" in data
        and read_health_hundredths(data) > 0
        and distance(point(data["position"]), point(field["spawn"]["startPoint"]))
        > field["spawn"]["safeRadius"]
    )


def start(player, field, monster, now):
    data = player["data"]
    require(eligible(data, field), "INVALID_PARTICIPANT", "안전구간 밖의 1인 필드 캐릭터가 필요합니다.")
    slot = field["slots"][monster["id"]]
    encounter = slot["encounter"]
    species = encounter["speciesId"]
    stats = field["species"][species]
    board = arena(field, secrets.choice(field["arenas"]))
    positions = select_battle_positions(board, 1, encounter["enemyCount"])
    attack, defense = player_stats(data)
    units = [
        dict(
            id=player["id"],
            side="ally",
            position=positions["ally"][0],
            hp=(read_health_hundredths(data) + 99) // 100,
            attack=attack,
            defense=defense,
            range=[1, 1],
        )
    ]
    power = max(
        1, (10 + 2 * stats["body"]) * (100 + 5 * stats["supportLevel"]) * stats["attackPercent"] // 10000
    )
    for index, pos in enumerate(positions["enemy"]):
        units.append(
            dict(
                id=f"enemy-{index}",
                side="enemy",
                position=pos,
                appearance=species,
                sizeClass=encounter.get("sizeClass") or ("large" if species == "giant" else "medium"),
                hp=stats["hp"],
                maxHp=stats["hp"],
                attack=power,
                defense=stats["defense"],
                range=stats["range"],
            )
        )
        equip_monster(units[-1], species, encounter.get("skillVariantId"))
    battle = dict(
        id=str(uuid4()),
        format=FORMAT,
        status="ACTIVE",
        version=0,
        turnId=1,
        participants=[player["id"]],
        channel=player["channel"],
        mapId=field["name"],
        monsterId=monster["id"],
        monsterInstanceId=monster["monsterInstanceId"],
        units=units,
        battlefield=board,
        drops=field["drops"][species],
        dissectionLevel=data.get("skills", {}).get("monster_dissection", 0),
        respawnSeconds=slot["group"]["respawnSeconds"],
        startedAt=now,
    )
    battle["equipmentWearPolicy"] = catalog()["wear"].copy()
    initialize_movement(battle)
    initialize_damage_random(battle)
    monster.update(state="ENGAGED", battleId=battle["id"])
    data.pop("spectatorResult", None)
    data.pop("spectatedBattleId", None)
    data.update(mode="IN_BATTLE", battleId=battle["id"])
    return battle


def public_battle(battle, viewer=None, player_name=None):
    battle = companions.projected_battle(battle)
    view = {key: battle[key] for key in ("id", "status", "version", "turnId", "monsterId", "battlefield")}
    view["units"] = [
        {
            key: u[key]
            for key in (
                "id",
                "side",
                "position",
                "hp",
                "appearance",
                "sizeClass",
                "monsterVariantId",
                "nextTurnApRecoveryPenalty",
                "range",
                "name",
                "sourceKind",
                "ap",
                "maxAp",
                "automaticPlay",
            )
            if key in u
        }
        for u in battle["units"]
    ]
    actor = battle["units"][battle.get("actorIndex", 0)]
    if "partyId" in battle:
        view.update(ready=battle["ready"], votes=battle["votes"], preparationDeadline=battle["preparationDeadline"],
                    currentActorId=actor["id"] if battle["status"]=="ACTIVE" else None)
    if "movementRandom" in battle and battle["status"]=="ACTIVE" and viewer in (None, actor["id"]):
        view["movementOptions"] = preview(battle, actor)
    if "lastMovement" in battle:
        view["lastMovement"] = battle["lastMovement"]
    own = next((u for u in battle["units"] if u["id"]==viewer), actor)
    view["battleSkillActions"] = own.get("battleSkillActions", {})
    if "excludedSupporters" in battle:
        view["excludedSupporters"] = battle["excludedSupporters"]
    add_client_fields(view, battle, viewer, player_name)
    return view


def in_range(unit, pos, target):
    near, far = unit["range"]
    return near <= distance(point(pos), point(target["position"])) <= far


def strike(battle, source, target, guard=False, defense_multiplier=1):
    maximum = resolve_hit_damage(
        source["attack"], target["defense"] * defense_multiplier, guard, minimum_damage=1, guard_divisor=2
    )
    damage = roll_attack_damage(battle, maximum)
    target["hp"] = max(0, target["hp"] - damage)
    release_broken_links(battle)
    return damage


def record_action(battle, actor, action, target=None, *, motion="melee", damage=None, action_id=None, movement=None):
    sequence = battle.get("actionCount", 0)
    entry = dict(actorIndex=actor, action=action, turnId=battle["turnId"])
    if movement:
        entry.update(movement)
    if damage is not None:
        entry["damage"] = damage
        if target is not None:
            victim = battle["units"][target]
            # 이후 턴의 HP로 과거 타격을 사망 처리하지 않는다.
            entry["targetHealthDepleted"] = victim["hp"] <= 0
            if victim["side"] == "ally":
                entry["targetHp"] = victim["hp"]
    if action_id is not None:
        entry["actionId"] = action_id
    if target is not None:
        entry["presentation"] = dict(
            sequence=sequence,
            actorIndex=actor,
            targetIndex=target,
            motion=motion,
            hitTimes=[],
            outcomes=["hit"],
        )
    battle["actionCount"] = sequence + 1
    battle["spectatorActions"] = battle.get("spectatorActions", [])[-49:] + [entry]


def wear_support_weapon(battle, unit):
    weapon = unit["equipment"]["slots"].get("main_hand")
    policy = battle.get("equipmentWearPolicy")
    if not weapon or not weapon.get("currentDurability") or not policy:
        return
    if secrets.randbelow(10000) < policy["chanceBasisPoints"]:
        weapon["currentDurability"] = max(0, weapon["currentDurability"] - policy["loss"])
        if not weapon["currentDurability"]:
            if unit["side"] == "enemy":
                unit["attack"] = unit["unarmedAttack"]
                unit["basicAttackAvailable"] = unit["learnedSkills"].get("physical_activity", 0) > 0
                return
            unit["attack"], unit["defense"] = player_stats(
                dict(unit["baseStats"], equipmentLoadout=unit["equipment"])
            )


def automatic_action(battle, actor, target):
    reachable = in_range(actor, actor["position"], target)
    pattern = actor.get("automaticPattern")
    ap = actor.get("ap", 3)
    role = actor.get("storyCombatRole")
    if role == companions.GUARD_ONLY:
        return companions.GUARD_ONLY
    if role == companions.DEFENDER:
        choice = companions.escort_choice(battle, actor, target)
        if choice:
            return choice
    if guild_spear(actor):
        choice = skill_choice(battle, actor, dict(actionId=GUILD_THRUST))
        return choice or ("APPROACH" if not reachable and ap else "END_TURN")
    if not pattern:
        return ("ATTACK" if reachable else "APPROACH") if ap >= (3 if reachable else 1) else "END_TURN"
    require(
        isinstance(pattern, dict)
        and pattern.get("version") == 1
        and isinstance(pattern.get("rules"), list)
        and 1 <= len(pattern["rules"]) <= 10,
        "INVALID_PATTERN",
        "자동전투 패턴을 확인하세요.",
    )
    for rule in pattern["rules"]:
        condition = rule["condition"]
        if condition != "ALWAYS":
            group = (
                [actor]
                if condition == "SELF_HP"
                else [u for u in battle["units"] if u["side"] == actor["side"]]
            )
            if not any(
                u["hp"] and u["hp"] * 100 - u.get("hpOffset", 0) <= u["maxHp"] * rule["hpPercent"]
                for u in group
            ):
                continue
        action = rule["action"]
        if action == "SKILL":
            choice = skill_choice(battle, actor, rule)
            if choice:
                return choice
        if (action == "ATTACK" and ap < 3) or (action == "APPROACH" and ap < 1):
            continue
        if (
            action == "END_TURN"
            or (action == "ATTACK" and reachable)
            or (action == "APPROACH" and not reachable)
        ):
            return action
    return "END_TURN"


def player_auto_step(battle):
    """Select one legal command without mutating the active battle."""
    battle = companions.projected_battle(battle)
    hero = battle["units"][battle.get("actorIndex", 0)]
    require("ap" in hero, "INVALID_AUTOMATION", "AP 전투에서만 사용할 수 있습니다.")
    enemies = [u for u in battle["units"] if u["side"] == "enemy" and u["hp"]]
    target = min(enemies, key=lambda u: (distance(point(hero["position"]), point(u["position"])), u["id"]))
    choice = automatic_action(battle, hero, target)
    if isinstance(choice, tuple):
        key, _, recipient = choice
        return dict(type="SKILL", actionId=key, targetId=recipient["id"])
    if choice == "ATTACK":
        return dict(type="ATTACK", targetId=target["id"])
    if choice == "APPROACH":
        plan = approach(battle, hero, enemies, [hero["range"]])
        if plan and plan[2]:
            return dict(type=MOVE_ACTION, position=plan[2])
    return dict(type="END_TURN")


def record_automatic_move(battle, actor, index, destination):
    movement = move(battle, actor, destination)
    release_broken_links(battle)
    record_action(battle, index, MOVE_ACTION, movement=movement)


def automatic_turn(battle, actor, targets, guard=False):
    living = [target for target in targets if target["hp"]]
    if not living:
        return 0
    target = min(living, key=lambda u: distance(point(actor["position"]), point(u["position"])))
    index = battle["units"].index(actor)
    if actor.get("combatSkillPolicy") == 1:
        choice, target = decide(battle, actor, living)
        if choice == MOVE_ACTION:
            record_automatic_move(battle, actor, index, target)
            return 0
    else:
        choice = automatic_action(battle, actor, target)
    if choice == companions.FOLLOW:
        plan = approach(battle, actor, [battle["units"][0]], [(1, 1)])
        if plan and plan[2]:
            record_automatic_move(battle, actor, index, plan[2])
            return 0
        choice = companions.GUARD_ONLY
    if choice == companions.GUARD_ONLY:
        actor["guard"] = True
        record_action(battle, index, "GUARD")
        return 0
    if isinstance(choice, tuple):
        key, skill, recipient = choice
        hit = {}
        recipient = execute_skill(battle, actor, skill, recipient, key, hit=hit) or recipient
        record_action(battle, index, "SKILL", battle["units"].index(recipient),
                      motion="thrust" if key == GUILD_THRUST else "melee", action_id=key, **hit)
        if skill["skillId"] == "longsword_technique":
            wear_support_weapon(battle, actor)
        return 0
    if choice == "END_TURN":
        record_action(battle, index, "END_TURN")
        return 0
    if choice == "APPROACH":
        plan = approach(battle, actor, living, [actor["range"]])
        if plan and plan[2]:
            record_automatic_move(battle, actor, index, plan[2])
        else:
            record_action(battle, index, "END_TURN")
        return 0
    if "ap" in actor:
        actor["ap"] -= 3
    target, multiplier = hit_target(battle, target)
    victim = battle["units"].index(target)
    damage = strike(battle, actor, target, target.get("guard", False) or (guard and victim == 0), multiplier)
    record_action(battle, index, "ATTACK", victim, damage=damage)
    if actor["side"] == "ally":
        wear_support_weapon(battle, actor)
    return damage if victim == 0 else 0


def clear_previous_guard(battle):
    if battle.get("actorIndex", 0) or battle.get("roundStarted"):
        return
    for unit in battle["units"]:
        if unit["side"] == "ally" and not battle.get("continuingTurn"):
            for key in ("protectingId", "protectedById", "guard"):
                unit.pop(key, None)


def turn(battle, action, data):
    require(action.turnId == battle["turnId"], "STALE_TURN", "현재 턴을 확인하세요.")
    companions.restore_party(battle)
    hero = battle["units"][battle.get("actorIndex", 0)]
    enemies = [u for u in battle["units"] if u["side"] == "enemy"]
    clear_previous_guard(battle)
    if action.type == "GUARD":
        hero["guard"] = True
    if action.type == "SURRENDER":
        return "SURRENDER"
    movement = None
    hit = {}
    cost = {"ATTACK": 3, MOVE_ACTION: 1}.get(action.type, 0)
    if "ap" in hero:
        require(not cost or hero["ap"] >= cost, "INSUFFICIENT_AP", "행동력이 부족합니다.")
    if action.type == "SKILL":
        definition = hero.get("battleSkillActions", {}).get(action.actionId)
        require(definition, "SKILL_UNAVAILABLE", "장착 스킬을 확인하세요.")
        require(hero["ap"] >= definition["apCost"], "INSUFFICIENT_AP", "행동력이 부족합니다.")
        choice = skill_choice(battle, hero, dict(actionId=action.actionId, targetId=action.targetId,
                                                 condition="ALWAYS"))
        require(choice, "SKILL_UNAVAILABLE", "장착 스킬, 행동력, 장비와 대상을 확인하세요.")
        _, skill, target = choice
        target = execute_skill(battle, hero, skill, target, action.actionId, hit=hit) or target
    elif action.type == "ATTACK":
        target = next((u for u in enemies if u["id"] == action.targetId and u["hp"] > 0), None)
        require(
            target and in_range(hero, hero["position"], target), "OUT_OF_RANGE", "공격 대상을 확인하세요."
        )
        hit["damage"] = strike(battle, hero, target)
    elif action.type == MOVE_ACTION:
        dest = action.position and action.position.model_dump()
        movement = move(battle, hero, dest)
        cost = 0
        release_broken_links(battle)
    else:
        require(action.type in ("GUARD", "END_TURN"), "INVALID_ACTION", "지원하지 않는 행동입니다.")
    if "ap" in hero:
        hero["ap"] -= cost
    if action.type in ("ATTACK", "SKILL"):
        used = battle.setdefault("skillUses", {}).setdefault(hero["id"], {})
        key = skill["skillId"] if action.type == "SKILL" else "physical_activity"
        used[key] = used.get(key, 0) + 1
    victim = battle["units"].index(target) if action.type in ("ATTACK", "SKILL") else None
    record_action(battle, battle.get("actorIndex", 0), action.type, victim, movement=movement,
                  action_id=action.actionId if action.type == "SKILL" else None, **hit)
    if (not getattr(action, "endTurn", True) and action.type in (MOVE_ACTION, "ATTACK", "SKILL")
            and hero.get("ap", 0) > 0 and any(u["hp"] for u in enemies)):
        battle["continuingTurn"] = True
        write_health_hundredths(data, exact_hp(hero), hero["maxHp"])
        return None
    battle.pop("continuingTurn", None)
    if len(battle.get("participants", [])) > 1:
        return party_turn_end(battle, enemies)
    for ally in battle["units"][1:]:
        if ally["side"] == "ally" and ally["hp"]:
            recover_ap(ally, battle)
            while True:
                before = ally.get("ap", 0)
                automatic_turn(battle, ally, enemies)
                repeat = ally.get("automaticPattern") or ally.get("storyCompanion")
                if not repeat or ally.get("ap", 0) <= 0 or ally["ap"] >= before:
                    break
    if "hpOffset" in hero:
        write_health_hundredths(data, exact_hp(hero), hero["maxHp"])
    if not any(u["hp"] for u in enemies):
        return "WIN"
    damage = 0
    allies = [u for u in battle["units"] if u["side"] == "ally"]
    for enemy in enemies:
        if enemy["hp"] and hero["hp"]:
            recover_ap(enemy, battle)
            while hero["hp"]:
                before = enemy.get("ap", 0)
                damage += automatic_turn(battle, enemy, allies, action.type == "GUARD")
                if enemy.get("combatSkillPolicy") != 1 or not 0 < enemy["ap"] < before:
                    break
    if "hpOffset" in hero:
        write_health_hundredths(data, exact_hp(hero), hero["maxHp"])
    elif damage:
        health = max(0, read_health_hundredths(data) - damage * 100)
        write_health_hundredths(data, health, max(1, data["hp"] + 1))
    recover_ap(hero, battle)
    battle["turnId"] += 1
    return None if hero["hp"] else "LOSE"


def party_turn_end(battle, enemies):
    if not any(u["hp"] for u in enemies):
        return "WIN"
    allies = battle["units"][:len(battle["participants"])]
    battle["turnId"] += 1
    for index in range(battle["actorIndex"]+1, len(allies)):
        if allies[index]["hp"]:
            battle.update(actorIndex=index, roundStarted=True)
            return None
    for enemy in enemies:
        if not enemy["hp"]:
            continue
        recover_ap(enemy, battle)
        while any(u["hp"] for u in allies):
            before = enemy.get("ap", 0)
            automatic_turn(battle, enemy, allies)
            if enemy.get("combatSkillPolicy") != 1 or not 0 < enemy["ap"] < before:
                break
    if not any(u["hp"] for u in allies):
        return "LOSE"
    battle.update(actorIndex=0, roundStarted=False)
    clear_previous_guard(battle)
    for unit in allies:
        if unit["hp"]:
            recover_ap(unit, battle)
    battle["actorIndex"] = next(i for i,u in enumerate(allies) if u["hp"])
    return None


def loot(battle, outcome):
    drop = battle["drops"]
    if "dissectionLevel" in battle:
        from app.postgres_game_hunting import adjusted, release
        species = next(u["appearance"] for u in battle["units"] if u["side"] == "enemy")
        if species in release()[4]["difficultyBySpecies"]:
            drop = adjusted(drop, species, battle["dissectionLevel"])
    coins, materials, rolls = 0, {}, []
    for unit in battle["units"]:
        if unit["side"] != "enemy" or unit["hp"]:
            continue
        coins += drop["coins"]
        for item in drop["materials"]:
            roll = secrets.randbelow(10000)
            qty = 0
            if roll < item["chanceBasisPoints"]:
                qty = item["minimum"] + secrets.randbelow(item["maximum"] - item["minimum"] + 1)
            if outcome == "SURRENDER":
                qty -= sum(secrets.randbelow(10000) < 5000 for _ in range(qty))
            key = item["materialId"]
            rolls.append(dict(unitId=unit["id"], materialId=key, roll=roll, quantity=qty))
            if qty:
                materials[key] = materials.get(key, 0) + qty
    battle["lootRolls"] = rolls
    return dict(
        battleId=battle["id"],
        result=outcome,
        xp=0,
        coins=coins,
        materials=[dict(materialId=k, quantity=v) for k, v in materials.items()],
    )
