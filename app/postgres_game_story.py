"""가람편 발행본의 현재 단계와 서버가 승인한 사건만 저장한다."""

from functools import lru_cache
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.battle_damage import initialize_damage_random
from app.postgres_game_combat import FORMAT, arena, player_stats
from app.postgres_game_inventory import catalog
from app.postgres_game_support import deploy
from app.rule_errors import require
from app.story_engine import (
    StoryPlaybackState,
    advance_story_playback,
    project_story_step,
    start_story_playback,
)
from app.story_release import load_release
from slime_core.battle_spawn_positions import select_battle_positions
from slime_core.health_precision import read_health_hundredths

release = lru_cache(maxsize=1)(load_release)


def image_url(asset):
    digest = release()[0]["assets"][asset]["sha256"]
    return f"/v1/game/story/illustrations/{asset}?sha256={digest}"


def opening():
    _, graphs = release()
    graph = graphs["opening"]
    frames = []
    state = start_story_playback(graph, "opening", facts={"openingPending": True})
    while graph.steps[state.step_id]["op"] == "show":
        step = graph.steps[state.step_id]
        frames.append(
            {
                "id": state.step_id,
                "op": "show",
                "url": image_url(step["asset"]),
                "durationMs": step["durationMs"],
            }
        )
        state = advance_story_playback(graph, state, request_id=state.current_request_id, event="shown")
    return {"hash": graph.digest, "frames": frames}


def current(data):
    doc, graphs = release()
    saved = data.get("garamPlayback")
    scene = saved["sceneId"] if saved else "opening"
    graph = graphs[scene]
    state = (
        StoryPlaybackState.restore_story_checkpoint(graph, saved["checkpoint"])
        if saved
        else start_story_playback(graph, "opening", facts={"openingPending": True})
    )
    return scene, graph, state, doc["scenes"][scene].get("bindings", {})


def required_region(step, state, bindings):
    regions = bindings.get("regions", {})
    if step["op"] == "arrive":
        return regions[step["region"]]
    if step["op"] == "battle":
        encounter = bindings["encounters"][step["encounter"]]
        return {"position": dict(encounter["encounterPosition"], mapId=encounter["mapId"])}
    if "at" in step:
        return {"position": bindings["positions"][step["at"]]}
    if not state.sequence:
        return regions.get("entry")
    return None


def view(data):
    if data.get("achievementSeasonId") != "initial":
        return None
    try:
        scene, graph, state, bindings = current(data)
    except (ValueError, TypeError, KeyError):
        return {"status": "CHECKPOINT_MISMATCH"}
    step = graph.steps[state.step_id]
    result = project_story_step(graph, state)
    result.update(sceneId=scene, stepId=state.step_id)
    if state.completed:
        return result
    result["region"] = required_region(step, state, bindings)
    picture_id = bindings.get("illustrations", {}).get("screens", {}).get(state.step_id)
    picture = release()[0]["scenes"][scene].get("pictures", {}).get(picture_id)
    if picture and picture.get("asset"):
        result["illustration"] = {"url": image_url(picture["asset"]), "alt": picture["alt"]}
    if step["op"] == "show":
        result["url"] = image_url(step["asset"])
    op = step["op"]
    if op == "inspect":
        result["targets"] = [{"id": k, "label": bindings["inspections"][k]["label"]} for k in step["targets"]]
        result["findings"] = data["garamPlayback"].get("findings", {})
    elif op == "interact":
        result["action"] = step["action"]
    elif op == "battle":
        result["action"] = "BATTLE"
    elif op == "choice":
        pass
    else:
        result["action"] = {"WAIT_INPUT": "CONTINUE", "WAIT_ANIMATION": "SHOWN"}.get(
            result["status"], "CONFIRM"
        )
    return result


def advance(data, event, value=None):
    scene, graph, state, _ = current(data)
    saved = data.setdefault("garamPlayback", {})
    step = graph.steps[state.step_id]
    state = advance_story_playback(
        graph, state, request_id=state.current_request_id, event=event, value=value
    )
    if event == "choice":
        saved.setdefault("choices", {})[scene + "/" + step["id"]] = value
    if state.completed and scene not in saved.setdefault("completedScenes", []):
        saved["completedScenes"].append(scene)
    if state.completed and step.get("nextScene"):
        scene = step["nextScene"]
        state = start_story_playback(release()[1][scene], scene)
    saved.update(sceneId=scene, checkpoint=state.save_story_checkpoint(), findings={})


def begin_battle(db, player, field, scene, state, encounter, now, fields):
    data = player["data"]
    require(
        not data.get("partyId") and not data.get("requiresStartSpawn") and read_health_hundredths(data) > 0,
        "INVALID_PARTICIPANT",
        "전투 가능한 1인 캐릭터가 필요합니다.",
    )
    board = arena(field, field["arenas"][0])
    enemies = encounter.get("opponents") or [
        {"combatStats": encounter["monsterStats"], "battleActor": "slime"}
    ]
    positions = select_battle_positions(board, 1, len(enemies))
    attack, defense = player_stats(data)
    units = [
        {
            "id": player["id"],
            "side": "ally",
            "position": positions["ally"][0],
            "hp": (read_health_hundredths(data) + 99) // 100,
            "attack": attack,
            "defense": defense,
            "range": [1, 1],
        }
    ]
    for i, enemy in enumerate(enemies):
        units.append(
            dict(
                id=f"story-{i}",
                side="enemy",
                position=positions["enemy"][i],
                appearance=enemy["battleActor"],
                range=[1, 1],
                **enemy["combatStats"],
            )
        )
        opponent = units[-1]
        opponent.setdefault("maxHp", opponent["hp"])
        if not encounter.get("opponents"):
            from app.postgres_game_monsters import equip_monster
            equip_monster(opponent, enemy["battleActor"])
        else:
            opponent["storyOpponent"] = True
            opponent["nameTranslations"] = {k: enemy[k] for k in ("ko", "en") if k in enemy}
            opponent["name"] = enemy.get("ko") or "상대"
    bid = str(uuid4())
    battle = {
        "id": bid,
        "format": FORMAT,
        "status": "ACTIVE",
        "version": 0,
        "turnId": 1,
        "participants": [player["id"]],
        "channel": player["channel"],
        "mapId": field["name"],
        "monsterId": "story:" + scene,
        "units": units,
        "battlefield": board,
        "storySceneId": scene,
        "storyRequest": state.current_request_id,
        "startedAt": now,
        "equipmentWearPolicy": catalog()["wear"].copy(),
    }
    from app.postgres_game_movement import initialize_movement
    initialize_movement(battle)
    deploy(db, player, battle, now, fields)
    initialize_damage_random(battle)
    db.execute(
        "INSERT INTO game.battles(id,channel,data) VALUES (%s,%s,%s)", (bid, player["channel"], Jsonb(battle))
    )
    data.pop("spectatorResult", None)
    data.pop("spectatedBattleId", None)
    data.update(mode="IN_BATTLE", battleId=bid)
    return {"battleId": bid}


def act(db, player, field, body, now, fields=None):
    data = player["data"]
    require(data.get("achievementSeasonId") == "initial", "STORY_LOCKED", "가람편 캐릭터가 필요합니다.")
    projected = view(data)
    require(
        projected.get("requestId") and projected["status"] != "COMPLETED",
        "STORY_UNAVAILABLE",
        "실행 단계를 확인하세요.",
    )
    scene, graph, state, bindings = current(data)
    step = graph.steps[state.step_id]
    if body.stepRequestId is not None:
        require(
            body.stepRequestId == state.current_request_id, "STALE_STATE", "현재 이야기 단계를 확인하세요."
        )
    region = projected.get("region")
    if region:
        pos = region["position"]
        cells = region.get("cells", [{"column": pos["column"], "row": pos["row"]}])
        require(
            field["name"] == pos["mapId"] and data["position"] in cells,
            "STORY_POSITION",
            "목표 지점에 도착하세요.",
        )
    action = body.action
    if step["op"] == "choice":
        require(action in {o["id"] for o in step["options"]}, "INVALID_CHOICE", "선택지를 확인하세요.")
        advance(data, "choice", action)
    elif step["op"] == "inspect":
        findings = data["garamPlayback"].setdefault("findings", {})
        require(
            action in step["targets"] and action not in findings, "INVALID_TARGET", "조사 대상을 확인하세요."
        )
        findings[action] = bindings["inspections"][action]["finding"]
        if len(findings) == len(step["targets"]):
            data["garamPlayback"].setdefault("evidence", {})[scene + "/" + step["id"]] = findings
            advance(data, "approved")
        return {"finding": findings[action]}
    else:
        require(action == projected["action"], "INVALID_ACTION", "현재 단계에 허용된 행동이 아닙니다.")
        if step["op"] == "battle":
            return begin_battle(
                db, player, field, scene, state, bindings["encounters"][step["encounter"]], now, fields or {}
            )
        event = {"WAIT_INPUT": "continue", "WAIT_ANIMATION": "shown"}.get(projected["status"], "approved")
        advance(data, event)
    return {}


def finish_story_battle(data, battle, outcome, now):
    scene, graph, state, bindings = current(data)
    require(
        scene == battle["storySceneId"] and state.current_request_id == battle["storyRequest"],
        "STORY_CHANGED",
        "전투와 이야기 진행 상태가 다릅니다.",
    )
    encounter = bindings["encounters"][graph.steps[state.step_id]["encounter"]]
    advance(data, "battle", {"WIN": "victory", "LOSE": "defeat", "SURRENDER": "escape"}[outcome])
    pos = encounter["returnPosition"]
    data.update(
        mode="FIELD",
        battleId=None,
        position=pos,
        lastPosition=pos,
        healthBattleEndedAt=now,
        lastResult={"battleId": battle["id"], "result": outcome, "xp": 0, "coins": 0, "materials": []},
    )
    if outcome == "LOSE":
        data.update(healthRecoveryPending=True, soloRecoveryAt=now)
    battle.update(status="FINISHED", result=outcome, finishedAt=now)
