"""가람편 발행본의 현재 단계와 서버가 승인한 사건만 저장한다."""

from uuid import uuid4

from psycopg.types.json import Jsonb

from app.postgres_game_battle_view import attach_final_action, story_opponent_appearance

from app.battle_damage import initialize_damage_random
from app.postgres_game_combat import FORMAT, WORLD_UNAVAILABLE, arena, player_stats
from app.postgres_game_inventory import catalog
from app.postgres_game_support import deploy
from app.rule_errors import require
from app import dev_story, story_depot, story_confirmations
from app.story_engine import (
    advance_story_playback,
    project_story_step,
    start_story_playback,
)
from app.story_continuation import restore_progress
from app.story_engine.player import FINISH_INSPECTION
from app.story_live import LiveRelease
from app.story_release import SPEAKERS, portraits, story_root
from slime_core.battle_spawn_positions import select_battle_positions
from slime_core.health_precision import read_health_hundredths

INSPECT = "inspect"
COLLECTED = "collected"
INVALID_TARGET = "INVALID_TARGET"
APPROVED = "approved"
EVIDENCE = "evidence"
FINDINGS = "findings"
FIXED_BATTLEFIELD = "battlefieldId"
ENTRY_LABEL = "entryLabel"
ENTRY_REGION = "entryRegion"
STORY_POSITION = "STORY_POSITION"
release = LiveRelease()


def image_url(asset, doc):
    digest = doc["assets"][asset]["sha256"]
    return f"/v1/game/story/illustrations/{asset}?sha256={digest}"


def opening():
    doc, graphs = release()
    graph = graphs["opening"]
    frames = []
    state = start_story_playback(graph, "opening", facts={"openingPending": True})
    while graph.steps[state.step_id]["op"] == "show":
        step = graph.steps[state.step_id]
        frames.append(
            {
                "id": state.step_id,
                "op": "show",
                "url": image_url(step["asset"], doc),
                "durationMs": step["durationMs"],
            }
        )
        state = advance_story_playback(graph, state, request_id=state.current_request_id, event="shown")
    return {"hash": graph.digest, "frames": frames}


def current(data, snapshot=None):
    doc, graphs = snapshot or release()
    saved = data.get("garamPlayback")
    scene = saved["sceneId"] if saved else "opening"
    graph = graphs[scene]
    state = (
        restore_progress(saved, graph, (doc, graphs))
        if saved
        else start_story_playback(graph, "opening", facts={"openingPending": True})
    )
    return scene, graph, state, doc["scenes"][scene].get("bindings", {})


def required_region(step, state, bindings, header):
    regions = bindings.get("regions", {})
    if step["op"] == "arrive":
        return regions[step["region"]]
    if step["op"] == "battle":
        encounter = bindings["encounters"][step["encounter"]]
        return {"position": dict(encounter["encounterPosition"], mapId=encounter["mapId"])}
    if "at" in step:
        return {"position": bindings["positions"][step["at"]]}
    if not state.sequence:
        return regions.get(header.get(ENTRY_REGION, "entry"))
    return None


def portrait(actor):
    if actor in SPEAKERS:
        key = SPEAKERS[actor] + "-face-v1"
        record = portraits(story_root()).get(key)
        if record:
            return f"/v1/game/story/illustrations/{key}?sha256={record['sha256']}"


FIELD_OPS = {"motion", "moveVisual", "appear", "disappear", "face", "camera"}


def project_stage(graph, state, bindings, map_id):
    stage = bindings.get("stage")
    stages = bindings.get("stages", {})
    if not stage:
        stage = stages.get(map_id)
        if not map_id and len(stages) == 1:
            stage = next(iter(stages.values()))
    if not stage or (map_id and stage["mapId"] != map_id):
        return None

    # directionMaps는 연출 명령 ID가 아닌 해당 연출을 시작한 대사 ID로 등록된다.
    anchors = dict(stage["anchors"])
    cast = {name: dict(pose) for name, pose in stage["cast"].items()}
    # 등장 명령이 있는 배우는 등장 전까지 초기 배치에서 제외한다.
    for item in graph.steps.values():
        if item["op"] == "appear":
            cast.pop(item["actor"], None)
    result = dict(mapId=stage["mapId"], anchors=anchors, cast=cast)
    direction_map = None
    for key, command in graph.steps.items():
        if command["op"] not in FIELD_OPS:
            direction_map = bindings.get("directionMaps", {}).get(key)
        if stages and direction_map != stage["mapId"]:
            if key == state.step_id:
                break
            continue
        if key == state.step_id:
            if command["op"] in FIELD_OPS:
                result["pendingDirection"] = True
            break
        actor = command.get("actor")
        op = command["op"]
        if op not in FIELD_OPS:
            continue
        # 직전 명령의 재생 자료만 공개한다. 이전 이동은 도착점만 복원한다.
        confirmed = command.get("next") == state.step_id
        if confirmed:
            result.update(sourceStepId=key, slot=state.sequence,
                          directions=[{k: command[k] for k in (
                              "op", "actor", "clip", "anchor", "direction", "path", "durationMs",
                              "focus", "mode", "zoom", "skippable") if k in command}])
        if op == "moveVisual" and actor in cast:
            path = stage["paths"][command["path"]]
            if confirmed:
                result["movement"] = dict(kind="dialogue", actor=actor, step=command["path"],
                                          origin=anchors[cast[actor]["anchor"]], cells=path)
            anchor = "end-" + key
            anchors[anchor] = path[-1]
            cast[actor]["anchor"] = anchor
        elif op == "disappear":
            cast.pop(actor, None)
        elif op == "appear":
            cast[actor] = dict(anchor=command["anchor"], direction=command.get("direction", "right"))
        elif op == "face" and actor in cast:
            cast[actor]["direction"] = command["direction"]
    return result


def story_combat_power(data):
    from app.postgres_game_tactics import capture_tactics
    from slime_core.player_precision import read_attribute_hundredths

    unit = {"equipment": data.get("equipmentLoadout") or {"slots": {}}}
    capture_tactics(unit, data)
    attack, defense = player_stats(data)
    maximum = 5 + 5 * read_attribute_hundredths(data, "body") // 100
    return maximum + 2 * attack + 3 * defense + 2 * unit["maxAp"]


def ordered_findings(step, findings):
    """조사 순서와 DB의 키 정렬에 관계없이 원장의 대상 순서대로 확인한 단서만 반환한다."""
    return {key: findings[key] for key in step["targets"] if key in findings}


def collected_findings(saved, scene, graph):
    evidence = saved.get(EVIDENCE, {})
    result = {}
    for key, step in graph.steps.items():
        if step["op"] == INSPECT:
            result.update(ordered_findings(step, evidence.get(f"{scene}/{key}", {})))
    return result


def view(data, fields=None, *, db=None):
    if data.get("achievementSeasonId") != "initial":
        return None
    try:
        snapshot = release()
        doc = snapshot[0]
        scene, graph, state, bindings = current(data, snapshot)
    except (ValueError, TypeError, KeyError):
        return {"status": "CHECKPOINT_MISMATCH"}
    step = graph.steps[state.step_id]
    result = project_story_step(graph, state)
    result.update(sceneId=scene, stepId=state.step_id, title=graph.header.get("title"))
    if state.completed:
        return result
    region = required_region(step, state, bindings, graph.header)
    # 위치별 안내를 우선하고 공용 원장의 지역 객체에는 장면 문구를 쓰지 않는다.
    if region and not state.sequence and not region.get("label") and graph.header.get(ENTRY_LABEL):
        region = dict(region, label=graph.header[ENTRY_LABEL])
    result["region"] = region
    result["beatIndex"] = state.sequence
    stage = project_stage(graph, state, bindings, data.get("lastMapId"))
    if stage:
        result["fieldStage"] = stage
    original = bindings.get("narration", {}).get(state.step_id, [])
    draft = dev_story.current_copy(db, scene, state.step_id, step["op"])
    narration = dev_story.apply_copy(result, original, draft)
    if step["op"] == "say":
        result["speakerPortrait"] = portrait(result["actor"])
    turns = []
    for line in narration:
        turn = dict(speaker=line["actor"], line=line["text"], speakerPortrait=portrait(line["actor"]))
        if line.get("picture") in doc["scenes"][scene].get("pictures", {}):
            image = doc["scenes"][scene]["pictures"][line["picture"]]
            turn["propImage"] = dict(url=image_url(image["asset"], doc), alt=image["alt"], kind="scene")
        turns.append(turn)
    if turns:
        result["readingTurns"] = turns
    picture_id = bindings.get("illustrations", {}).get("screens", {}).get(state.step_id)
    picture = doc["scenes"][scene].get("pictures", {}).get(picture_id)
    if picture and picture.get("asset"):
        result["illustration"] = {"url": image_url(picture["asset"], doc), "alt": picture["alt"]}
    if step["op"] == "show":
        result["url"] = image_url(step["asset"], doc)
    op = step["op"]
    if op == "complete":
        result["releaseEnd"] = not step.get("nextScene")
        previous = data.get("garamPlayback", {}).get("lastObjective")
        if previous and previous["sceneId"] == scene:
            result["objective"] = previous["text"]
    if step.get("findingsView") == COLLECTED:
        result[FINDINGS] = collected_findings(data["garamPlayback"], scene, graph)
    if op == INSPECT:
        result["targets"] = [{"id": k, "label": bindings["inspections"][k]["label"]} for k in step["targets"]]
        findings = ordered_findings(step, data["garamPlayback"].get(FINDINGS, {}))
        result[FINDINGS] = findings
        if len(findings) == len(step["targets"]):
            result["action"] = FINISH_INSPECTION
    elif op == "interact":
        result["action"] = step["action"]
    elif op == "battle":
        encounter = bindings["encounters"][step["encounter"]]
        from app.story_companions import party_summary
        result["companions"] = party_summary(scene)
        result["action"] = "BATTLE"
        if "recommendedPower" in encounter:
            result["recommendedPower"] = encounter["recommendedPower"]
            if "body" in data.get("attributes", {}):
                result["playerPower"] = story_combat_power(data)
        if encounter.get("label"):
            result["label"] = encounter["label"]
    elif op == "choice":
        pass
    else:
        result["action"] = {"WAIT_INPUT": "CONTINUE", "WAIT_ANIMATION": "SHOWN"}.get(
            result["status"], "CONFIRM"
        )
    story_depot.project(result, data, scene, state.step_id, graph.steps)
    # 창고 미로가 목적지를 입구로 바꾼 뒤 최종 맵의 번역명을 붙인다.
    if result["region"] and fields:
        destination = fields.get(result["region"]["position"]["mapId"], {})
        names = destination.get("worldV2", {}).get("nameTranslations")
        if names:
            result["region"] = dict(result["region"], mapNameTranslations=names)
    return result


def advance(data, event, value=None):
    snapshot = release()
    scene, graph, state, _ = current(data, snapshot)
    saved = data.get("garamPlayback", {})
    step = graph.steps[state.step_id]
    state = advance_story_playback(
        graph, state, request_id=state.current_request_id, event=event, value=value
    )
    story_confirmations.save_confirmations(saved, snapshot, scene, step)
    data["garamPlayback"] = saved
    if step.get("objective"):
        saved["lastObjective"] = {"sceneId": scene, "text": step["objective"]}
    if event == "choice":
        saved.setdefault("choices", {})[scene + "/" + step["id"]] = value
    if state.completed and scene not in saved.setdefault("completedScenes", []):
        saved["completedScenes"].append(scene)
    if state.completed and step.get("nextScene"):
        scene = step["nextScene"]
        state = start_story_playback(snapshot[1][scene], scene)
    if state.completed or step.get("nextScene") or not story_depot.stage_at(scene, step["id"], graph.steps):
        saved.pop(story_depot.MAZE, None)
    saved.update(sceneId=scene, checkpoint=state.save_story_checkpoint(), findings={})


def story_battlefield(field, encounter):
    """전장 지정이 없는 기존 조우만 첫 전장을 사용한다. 잘못된 지정은 전투 생성 전에 거절한다."""
    available = field.get("arenas")
    require(available, WORLD_UNAVAILABLE, "현재 맵에 전장이 없습니다.")
    if FIXED_BATTLEFIELD not in encounter:
        return arena(field, available[0])
    identifier = encounter[FIXED_BATTLEFIELD]
    require(encounter.get("mapId") == field["name"] and identifier in available,
            WORLD_UNAVAILABLE, "스토리 지정 전장이 현재 맵에 등록되지 않았습니다.")
    return arena(field, identifier, fixed=True)


def begin_battle(db, player, field, scene, state, encounter, now, fields):
    data = player["data"]
    require(
        not data.get("partyId") and not data.get("requiresStartSpawn") and read_health_hundredths(data) > 0,
        "INVALID_PARTICIPANT",
        "전투 가능한 1인 캐릭터가 필요합니다.",
    )
    board = story_battlefield(field, encounter)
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
            opponent.update(story_opponent_appearance(opponent), storyOpponent=True)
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
            STORY_POSITION,
            "목표 지점에 도착하세요.",
        )
    action = body.action
    if story_depot.MAZE in projected and "stage" not in projected[story_depot.MAZE]:
        story_depot.move(data, projected[story_depot.MAZE], action)
        return {}
    if (scene, state.step_id) in story_depot.ROUTES:
        require(data.get("lastMapId") == field["name"], STORY_POSITION, "창고 입구를 확인하세요.")
    if step["op"] == "choice":
        require(action in {o["id"] for o in step["options"]}, "INVALID_CHOICE", "선택지를 확인하세요.")
        advance(data, "choice", action)
    elif step["op"] == INSPECT:
        saved = data["garamPlayback"]
        findings = projected[FINDINGS]
        if action == FINISH_INSPECTION:
            require(projected.get("action") == FINISH_INSPECTION, INVALID_TARGET, "모든 단서를 먼저 조사하세요.")
            advance(data, APPROVED)
            saved.setdefault(EVIDENCE, {})[f"{scene}/{step['id']}"] = findings
            return {}
        require(action in step["targets"] and action not in findings, INVALID_TARGET, "조사 대상을 확인하세요.")
        finding = bindings["inspections"][action]["finding"]
        saved[FINDINGS] = {**findings, action: finding}
        return {"finding": finding}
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
        lastResultVersion=2,
        lastResult={"battleId": battle["id"], "storySceneId": scene, "result": outcome,
                    "xp": 0, "coins": 0, "materials": []},
    )
    attach_final_action(data["lastResult"], battle, outcome)
    if outcome == "LOSE":
        data.update(healthRecoveryPending=True, soloRecoveryAt=now)
    battle.update(status="FINISHED", result=outcome, finishedAt=now)
