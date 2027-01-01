"""캐릭터 스토리 실행기 등록과 공통 전투 처리. 기존 조회·명령 호출 규약을 유지한다."""
import logging
import secrets
from app.story_fields import STORY_LAYOUTS
from app import story_monsters, story_inspection_sites
from app.domain.encounter_arenas import FIELD_ARENAS, REGION_ARENAS, position_candidates
from app.domain.battle_footprint import POSITION
from enum import StrEnum

from app import field_story, story_fields, arrival_payment, story_codes as codes, story_companions, trace_story, saenyeok_story
from app.story_engine.runtime import (FIXED_BATTLEFIELD, MAP_ID, BATTLE_ACTOR, BATTLE_SCENE, STORY_POSITION, Context, Program,
                                      StoryEngine, Venue, require_region, validate_request)
from app.story_playback import (
    release as release,
    current as current,
    CHOICES,
    REVIEW_FIELD_FACTS,
    scene_facts,
    start_scene,
)
from app.domain.vitality import maximum_health, player_health
from app.domain.battle_stats import BODY, HP
from app.domain.player_precision import ATTRIBUTES, ATTRIBUTE_POINT_FRACTION_SCALE, read_attribute_hundredths
from app.domain.health_precision import HEALTH_POINT_FRACTION_SCALE
from app.domain.action_points import battle_action_costs
from app import rule_codes, story_duel
from app.domain import game_states, story_regions

from uuid import uuid4

from psycopg.types.json import Jsonb

from app.postgres_game_battle_view import attach_final_action, story_opponent_appearance

from app.battle_damage import initialize_damage_random
from app.postgres_game_combat import (ArenaLockChanged, FIELD_NAME, FORMAT, WORLD_UNAVAILABLE,
                                      arena, charge_turn, player_stats)
from app.postgres_game_inventory import catalog
from app.postgres_game_support import deploy
from app.rule_errors import RuleError, require
from app import story_escort
from app import story_journey, dev_story, story_depot, story_confirmations, story_first_hunt
from app.story_engine import (
    advance_story_playback,
    project_story_step,
    start_story_playback,
)
from app.story_engine.player import FINISH_INSPECTION
from app.story_engine.pictures import enter_picture, reading_turn, stage_display, stage_picture
from app.story_release import SPEAKERS, portraits, story_root
from slime_engine.spawn import select_battle_positions
from app.domain.health_precision import display_health_ceiling, read_health_hundredths

TOWER_DEPARTURE_SCENE = "CS-GARAM-SC0007"
RECOMMENDED_BODY_BY_STEP = {
    ("CS-GARAM-SC0037", "entrance"): 5,
    ("CS-GARAM-SC0056", "gate"): 5,
}
RECOMMENDED_BODY_BY_SCENE = {
    "CS-GARAM-SC0011": 3,
    "CS-GARAM-SC0020": 4,
    "CS-GARAM-SC0022": 4,
    "CS-GARAM-SC0029": 5,
    "CS-GARAM-SC0030": 5,
    "CS-GARAM-SC0035": 5,
    "CS-GARAM-SC0036": 5,
    "CS-GARAM-SC0039": 5,
    "CS-GARAM-SC0041": 5,
    "CS-GARAM-SC0045": 5,
    "CS-GARAM-SC0046": 5,
    "CS-GARAM-SC0047": 5,
    "CS-GARAM-SC0048": 5,
    "CS-GARAM-SC0049": 5,
    "CS-GARAM-SC0050": 5,
    "CS-GARAM-SC0052": 5,
    "CS-GARAM-SC0053": 5,
    "CS-GARAM-SC0055": 5,
    "CS-GARAM-SC0057": 5,
}
CROSSING_SCENES = frozenset(("CS-GARAM-SC0017", "CS-GARAM-SC0018"))
CROSSING_RECOMMENDED_HP = 15
OBJECTIVE = "objective"
COMPARISON_ACTIONS = frozenset(("LINK_TESTIMONY", "VERIFY_WITNESS", "LINK_ORDERS"))
RECORD_VISIBILITY = "recordVisibility"
COMPARISON_RECORDS = "comparisonRecords"
RECORDS = "records"
INSPECT = codes.INSPECT
COLLECTED = "collected"
INVALID_TARGET = rule_codes.INVALID_TARGET
APPROVED = codes.EVENT_APPROVED
EVIDENCE = "evidence"
FINDINGS = "findings"
logger = logging.getLogger(__name__)
ENTRY_LABEL = "entryLabel"
ENTRY_REGION = "entryRegion"
INSPECTION_REGION_PREFIX = "inspection-"
STEP_POSITION = "at"


def image_url(asset, doc):
    digest = doc["assets"][asset]["sha256"]
    return f"/v1/game/story/illustrations/{asset}?sha256={digest}"


def opening():
    doc, graphs = release()
    graph = graphs["opening"]
    frames = []
    state = start_story_playback(graph, "opening", facts={"openingPending": True})
    while graph.steps[state.step_id]["op"] == codes.SHOW:
        step = graph.steps[state.step_id]
        frames.append(
            {
                "id": state.step_id,
                "op": codes.SHOW,
                "url": image_url(step["asset"], doc),
                "durationMs": step["durationMs"],
            }
        )
        state = advance_story_playback(graph, state, request_id=state.current_request_id, event=codes.EVENT_SHOWN)
    return {"hash": graph.digest, "frames": frames}


def required_region(step, state, bindings, header):
    regions = bindings.get("regions", {})
    if step["op"] == codes.ARRIVE:
        return regions[step["region"]]
    if step["op"] == codes.BATTLE:
        encounter = story_journey.encounter_for_step(bindings, step)
        return {"position": dict(encounter["encounterPosition"], mapId=encounter["mapId"])}
    if STEP_POSITION in step:
        site = step[STEP_POSITION]
        # 조사 도중에도 기존 도착 칸에서 확인을 마칠 수 있도록 같은 영역을 사용한다.
        if step["op"] == INSPECT and INSPECTION_REGION_PREFIX + site in regions:
            return regions[INSPECTION_REGION_PREFIX + site]
        return {POSITION: bindings["positions"][site]}
    if not state.sequence:
        return regions.get(header.get(ENTRY_REGION, "entry"))
    return None


def portrait(actor):
    if actor in SPEAKERS:
        key = SPEAKERS[actor] + "-face-v1"
        record = portraits(story_root()).get(key)
        if record:
            return f"/v1/game/story/illustrations/{key}?sha256={record['sha256']}"


SPEAKER_ROLES = "speakerRoles"
ILLUSTRATIONS = "illustrations"
SCREENS = "screens"


def scene_picture(bindings, step_id, saved):
    """합류 지문에서 직전 경로의 삽화를 유지한다. 조회만으로 진행 기록을 바꾸지 않는다."""
    picture = bindings.get(ILLUSTRATIONS, {}).get(SCREENS, {}).get(step_id)
    return stage_picture(picture, saved)


FIELD_OPS = {codes.MOTION, codes.MOVE_VISUAL, codes.APPEAR, codes.DISAPPEAR, codes.FACE, codes.CAMERA}


def stage_commands(graph, state, choices):
    """선택 합류 뒤에는 실제 지나온 경로의 동작만 복원한다."""
    cursor = graph.header["entry"]
    visited = set()
    while cursor and cursor not in visited:
        command = graph.steps[cursor]
        yield cursor, command
        if cursor == state.step_id:
            return
        visited.add(cursor)
        if command["op"] == story_confirmations.CHOICE:
            selected = choices.get(f'{graph.header["sceneId"]}/{cursor}')
            cursor = next((item["next"] for item in command["options"] if item["id"] == selected), None)
        elif command["op"] == story_confirmations.BATTLE:
            cursor = command[story_confirmations.VICTORY]
        else:
            cursor = command.get("next")


def project_stage(graph, state, bindings, map_id, choices=None):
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
        if item["op"] == codes.APPEAR:
            cast.pop(item["actor"], None)
    result = dict(mapId=stage["mapId"], anchors=anchors, cast=cast)
    direction_map = None
    commands = stage_commands(graph, state, choices) if choices and stage is bindings.get("stage") else graph.steps.items()
    for key, command in commands:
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
        if op == codes.MOVE_VISUAL and actor in cast:
            path = stage["paths"][command["path"]]
            if confirmed:
                result["movement"] = dict(kind="dialogue", actor=actor, step=command["path"],
                                          origin=anchors[cast[actor]["anchor"]], cells=path)
            anchor = "end-" + key
            anchors[anchor] = path[-1]
            cast[actor]["anchor"] = anchor
        elif op == codes.DISAPPEAR:
            cast.pop(actor, None)
        elif op == codes.APPEAR:
            cast[actor] = dict(anchor=command["anchor"], direction=command.get("direction", "right"))
        elif op == codes.FACE and actor in cast:
            cast[actor]["direction"] = command["direction"]
    return result


def growth_objective(data: dict, objective: str, recommended_body: int) -> str:
    """준비가 부족한 항목만 안내한다. 전투 입장이나 재도전 조건은 바꾸지 않는다."""
    if BODY not in data.get(ATTRIBUTES, {}):
        return objective
    if read_attribute_hundredths(data, BODY) < recommended_body * ATTRIBUTE_POINT_FRACTION_SCALE:
        return f"{objective} 신체를 {recommended_body}레벨까지 키운 뒤 HP를 모두 회복하고 도전하세요."
    if HP in data:
        health = player_health(data)
        if health.current_hundredths < health.maximum_hp * HEALTH_POINT_FRACTION_SCALE:
            return f"{objective} 전투 전에 휴식해 HP를 모두 회복하세요."
    return objective


def crossing_objective(data: dict, objective: str) -> str:
    """라온과 출발하기 전 실제 체력을 확인한다. 최대치가 낮으면 회복만으로 도달할 수 없다."""
    if HP not in data or BODY not in data.get(ATTRIBUTES, {}):
        return objective
    health = player_health(data)
    if health.current_hundredths >= CROSSING_RECOMMENDED_HP * HEALTH_POINT_FRACTION_SCALE:
        return objective
    if health.maximum_hp < CROSSING_RECOMMENDED_HP:
        return f"{objective} 신체를 키운 뒤 HP를 {CROSSING_RECOMMENDED_HP} 이상으로 회복하세요."
    return f"{objective} 전투 전에 휴식해 HP를 {CROSSING_RECOMMENDED_HP} 이상으로 회복하세요."


def story_combat_power(data):
    from app.postgres_game_tactics import capture_tactics

    unit = {"equipment": data.get("equipmentLoadout") or {"slots": {}}}
    capture_tactics(unit, data)
    attack, defense = player_stats(data)
    maximum = maximum_health(read_attribute_hundredths(data, BODY))
    return maximum + 2 * attack + 3 * defense + 2 * unit["maxAp"]


def ordered_findings(step, findings):
    """조사 순서와 DB의 키 정렬에 관계없이 원장의 대상 순서대로 확인한 단서만 반환한다."""
    return {key: findings[key] for key in step["targets"] if key in findings}


def comparison_records(step, bindings):
    """현재 대조에 쓰는 자료만 원장 순서로 보여 준다. 확인 전용 기록과 저장 상태는 건드리지 않는다."""
    if step.get("action") not in COMPARISON_ACTIONS or RECORD_VISIBILITY in step:
        return []
    catalog = bindings.get(RECORDS, {})
    return [
        dict(title=catalog[key][0], text=catalog[key][1])
        for key in step.get(story_confirmations.CONFIRM_IDS, ()) if key in catalog
    ]


def collected_findings(saved, scene, graph):
    evidence = saved.get(EVIDENCE, {})
    result = {}
    for key, step in graph.steps.items():
        if step["op"] == INSPECT:
            result.update(ordered_findings(step, evidence.get(f"{scene}/{key}", {})))
    return result


def view(data, fields=None, *, db=None):
    return ENGINE.project(Context(dict(data=data), db=db, fields=fields), Venue.FIELD)


def _project_graph(context: Context):
    data, fields, db = context.data, context.fields, context.db
    if data.get("achievementSeasonId") != story_confirmations.INITIAL_SEASON:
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
    choices = data.get("garamPlayback", {}).get(CHOICES, {})
    stage = project_stage(graph, state, bindings, data.get("lastMapId"), choices)
    if stage:
        result["fieldStage"] = stage
    original = bindings.get("narration", {}).get(state.step_id, [])
    draft = dev_story.current_copy(db, scene, state.step_id, step["op"])
    narration = dev_story.apply_copy(result, original, draft)
    escort = story_first_hunt.route(data, scene, state.step_id)
    if (scene, state.step_id) == (story_first_hunt.SCENE, story_first_hunt.ARRIVAL):
        sections, narration = story_first_hunt.split_passages(narration, original)
        if escort:
            narration = story_first_hunt.project(data, escort, result, sections)
    if step["op"] == codes.SAY:
        # 이름이 밝혀지기 전에는 해당 발화의 역할명만 보여 준다. 편집판에서 화자가 바뀌면 이전 배역을 적용하지 않는다.
        roles = bindings.get(SPEAKER_ROLES, {}).get(state.step_id, {})
        actor = result["actor"]
        result["actor"] = roles.get(actor, actor)
        result["speakerPortrait"] = portrait(result["actor"])
    pictures = doc["scenes"][scene].get("pictures", {})
    if narration:
        result["readingTurns"] = [
            reading_turn(line, pictures, portrait, lambda asset: image_url(asset, doc))
            for line in narration
        ]
    picture_id = scene_picture(bindings, state.step_id, data.get("garamPlayback", {}))
    picture = pictures.get(picture_id)
    display = None
    if not escort and picture and picture.get("asset"):
        display = dict(url=image_url(picture["asset"], doc), alt=picture["alt"])
    result.update(stage_display(picture_id, display))
    if step["op"] == codes.SHOW:
        result["url"] = image_url(step["asset"], doc)
    op = step["op"]
    # 보호 지점에서 출발할 때만 안내한다. 회복 후에는 원래 이동 목표만 남는다.
    if scene == TOWER_DEPARTURE_SCENE and op == codes.ARRIVE and HP in data:
        result.update(restBeforeTravel=True)
        health = player_health(data)
        if health.current_hundredths < health.maximum_hp * HEALTH_POINT_FRACTION_SCALE:
            result[OBJECTIVE] = f'{result[OBJECTIVE]} 출발 전 결계탑 보호 지점에서 휴식해 HP를 모두 회복하세요.'
    if amount := arrival_payment.active_amount(data, scene, step, bindings):
        result.update(arrivalReward=dict(moneyP=amount, alreadyClaimed=False))
    if op == story_journey.COMPLETE:
        if reward := story_journey.pending(data, scene):
            result[story_journey.PREVIEW] = reward
        result["releaseEnd"] = not step.get("nextScene")
        previous = data.get("garamPlayback", {}).get("lastObjective")
        if previous and previous["sceneId"] == scene:
            result[OBJECTIVE] = previous["text"]
    if step.get("findingsView") == COLLECTED:
        result[FINDINGS] = collected_findings(data["garamPlayback"], scene, graph)
    if op == INSPECT:
        result["targets"] = [{"id": k, "label": bindings["inspections"][k]["label"]} for k in step["targets"]]
        findings = ordered_findings(step, data["garamPlayback"].get(FINDINGS, {}))
        result[FINDINGS] = findings
        sites = story_inspection_sites.inspection_sites(step, bindings)
        story_inspection_sites.project_visit(result, data["garamPlayback"], sites, findings)
        if len(findings) == len(step["targets"]):
            result["action"] = FINISH_INSPECTION
    elif op == codes.INTERACT:
        result["action"] = step["action"]
        if records := comparison_records(step, bindings):
            result[COMPARISON_RECORDS] = records
    elif op == codes.BATTLE:
        encounter = story_journey.encounter_for_step(bindings, step)
        recommended_body = RECOMMENDED_BODY_BY_STEP.get((scene, state.step_id), RECOMMENDED_BODY_BY_SCENE.get(scene))
        if recommended_body is not None:
            result[OBJECTIVE] = growth_objective(data, result[OBJECTIVE], recommended_body)
        elif scene in CROSSING_SCENES:
            result[OBJECTIVE] = crossing_objective(data, result[OBJECTIVE])
        result["companions"] = story_companions.party_summary(scene, state.step_id)
        result["action"] = "BATTLE"
        if story_companions.RECOMMENDED_POWER in encounter:
            result[story_companions.RECOMMENDED_POWER] = encounter[story_companions.RECOMMENDED_POWER]
            if BODY in data.get(ATTRIBUTES, {}):
                result["playerPower"] = story_combat_power(data)
        if encounter.get("label"):
            result["label"] = encounter["label"]
    elif escort:
        result["action"] = story_first_hunt.COMMAND + escort["stop"]
    elif op == codes.CHOICE:
        pass
    else:
        result["action"] = {codes.WAIT_INPUT: codes.ACTION_CONTINUE, codes.WAIT_ANIMATION: codes.ACTION_SHOWN}.get(
            result["status"], "CONFIRM"
        )
    story_depot.project(result, data, scene, state.step_id, graph.steps)
    story_escort.project(result, data)
    # 창고 미로가 목적지를 입구로 바꾼 뒤 최종 맵의 번역명을 붙인다.
    if result["region"] and fields:
        destination = fields.get(result["region"]["position"]["mapId"], {})
        names = destination.get("worldV2", {}).get("nameTranslations")
        if names:
            result["region"] = dict(result["region"], mapNameTranslations=names)
    return result


def advance(data, event, value=None, *, now=None):
    snapshot = release()
    scene, graph, state, bindings = current(data, snapshot)
    saved = data.get("garamPlayback", {})
    step = graph.steps[state.step_id]
    review = data.get(story_journey.REVIEW) or {}
    review_fields = review.get(REVIEW_FIELD_FACTS, {}).get(scene)
    state = advance_story_playback(
        graph, state, request_id=state.current_request_id, event=event, value=value,
        facts=scene_facts(saved, bindings, review_fields=review_fields),
    )
    if state.completed and step["op"] == story_journey.COMPLETE and now is not None:
        story_journey.grant_completion(data, scene, now)
    screens = bindings.get(ILLUSTRATIONS, {}).get(SCREENS, {})
    next_picture = None if state.completed else screens.get(state.step_id)
    enter_picture(saved, next_picture, screens.get(step["id"]))
    story_confirmations.save_confirmations(saved, snapshot, scene, step)
    data["garamPlayback"] = saved
    if step.get("objective"):
        saved["lastObjective"] = {"sceneId": scene, "text": step["objective"]}
    if event == story_confirmations.CHOICE:
        saved.setdefault(CHOICES, {})[scene + "/" + step["id"]] = value
    if state.completed and scene not in saved.setdefault("completedScenes", []):
        saved["completedScenes"].append(scene)
    if state.completed and step.get("nextScene"):
        # 다음 장면 첫 단계가 자동 분기이면 완료 입력에서 한 번만 검수 조건을 적용한다.
        scene = step["nextScene"]
        entry_fields = review.pop(REVIEW_FIELD_FACTS, {}).get(scene)
        _, _, state, _ = start_scene(snapshot, saved, scene, review_fields=entry_fields)
    if state.completed or step.get("nextScene") or not story_depot.stage_at(scene, step["id"], graph.steps):
        saved.pop(story_depot.MAZE, None)
    saved.pop(story_inspection_sites.VISIT, None)
    saved.update(sceneId=scene, checkpoint=state.save_story_checkpoint(), findings={})


class ArenaFailure(StrEnum):
    NO_ARENAS = "no_arenas"
    UNREGISTERED = "unregistered"
    LOCK_CHANGED = "lock_changed"
    VALIDATION_FAILED = "validation_failed"


def _log_arena_failure(reason: ArenaFailure, map_id, identifier):
    """요청 본문과 원본 예외 메시지는 서버 진단 로그에서 제외한다."""
    logger.warning("story_battlefield reason=%s map=%s battlefield=%s", reason, map_id, identifier)


# 일반 조우 영역에서 제외된 산길 감시대는 지정된 두 장면에서만 사용한다.
_DRY_CREEK_WATCH = ("dry-creek", "dry-creek-field-5")
_FIXED_SCENE_ARENAS = {
    "CS-GARAM-SC0245": _DRY_CREEK_WATCH,
    "CS-GARAM-SC0248": _DRY_CREEK_WATCH,
}


def _registered_story_arena(field, identifier, scene_id):
    if not isinstance(identifier, str):
        return False
    return (
        identifier in field[FIELD_ARENAS]
        or identifier in field.get(STORY_LAYOUTS, {})
        or _FIXED_SCENE_ARENAS.get(scene_id) == (field[FIELD_NAME], identifier)
    )


def story_battlefield(field, encounter, leader_position=None, *, scene_id=None):
    """고정 지정이 우선이며 영역이 있는 맵의 미지정 조우는 선두 위치를 따른다."""
    available = field.get(FIELD_ARENAS)
    map_id = field.get(FIELD_NAME)
    identifier = encounter.get(FIXED_BATTLEFIELD)
    if not available:
        _log_arena_failure(ArenaFailure.NO_ARENAS, map_id, identifier)
        raise RuleError(WORLD_UNAVAILABLE, "현재 맵에 전장이 없습니다.")

    fixed = FIXED_BATTLEFIELD in encounter
    if not fixed:
        if REGION_ARENAS in field:
            candidates = position_candidates(field, leader_position)
            require(bool(candidates), WORLD_UNAVAILABLE, "선두 위치에 전투 영역이 없습니다.")
            identifier = secrets.choice(candidates)
        else:
            identifier = available[0]
    elif encounter.get(MAP_ID) != field[FIELD_NAME] or not _registered_story_arena(field, identifier, scene_id):
        _log_arena_failure(ArenaFailure.UNREGISTERED, map_id, identifier)
        raise RuleError(WORLD_UNAVAILABLE, "스토리 지정 전장이 현재 맵에 등록되지 않았습니다.")

    try:
        if fixed:
            return arena(field, identifier, fixed=True)
        return arena(field, identifier)
    except ArenaLockChanged:
        _log_arena_failure(ArenaFailure.LOCK_CHANGED, map_id, identifier)
        raise
    except RuleError as error:
        if error.code == WORLD_UNAVAILABLE:
            _log_arena_failure(ArenaFailure.VALIDATION_FAILED, map_id, identifier)
        raise


def begin_battle(db, player, field, scene, state, encounter, now, fields):
    data = player["data"]
    require(
        not data.get("partyId") and not data.get("requiresStartSpawn") and read_health_hundredths(data) > 0,
        rule_codes.INVALID_PARTICIPANT,
        "전투 가능한 1인 캐릭터가 필요합니다.",
    )
    board = story_battlefield(field, encounter, data.get(POSITION), scene_id=scene)
    enemies = story_monsters.battle_enemies(encounter)
    try:
        positions = select_battle_positions(board, 1, len(enemies))
    except ValueError as error:
        raise RuleError(WORLD_UNAVAILABLE, "전투 시작 칸과 편성 인원을 확인하세요.") from error
    attack, defense = player_stats(data)
    units = [
        {
            "id": player["id"],
            "side": "ally",
            "position": positions["ally"][0],
            "hp": display_health_ceiling(data),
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
                range=enemy.get(story_duel.ATTACK_RANGE, [1, 1]),
                **enemy["combatStats"],
            )
        )
        opponent = units[-1]
        story_duel.configure(opponent, enemy)
        opponent.setdefault("maxHp", opponent["hp"])
        if not encounter.get(story_monsters.OPPONENTS):
            from app.postgres_game_monsters import equip_monster
            equip_monster(opponent, enemy["battleActor"])
        else:
            opponent.update(story_opponent_appearance(opponent), storyOpponent=True)
            opponent["nameTranslations"] = {k: enemy[k] for k in ("ko", "en") if k in enemy}
            opponent["name"] = enemy.get("ko") or "상대"
    battle_catalog = catalog()
    bid = str(uuid4())
    battle = {
        "id": bid,
        "format": FORMAT,
        "status": game_states.BATTLE_ACTIVE,
        "version": 0,
        "turnId": 1,
        "participants": [player["id"]],
        "channel": player["channel"],
        "mapId": field["name"],
        "monsterId": "story:" + scene,
        "units": units,
        "battlefield": board,
        "storySceneId": scene,
        story_companions.STORY_STEP_ID: state.step_id,
        "storyRequest": state.current_request_id,
        "startedAt": now,
        **battle_action_costs(battle_catalog),
        "equipmentWearPolicy": battle_catalog["wear"].copy(),
    }
    from app.postgres_game_movement import initialize_movement
    initialize_movement(battle, catalog=battle_catalog)
    if story_companions.ROSTER in encounter:
        battle[story_companions.ROSTER] = encounter[story_companions.ROSTER]
    deploy(db, player, battle, now, fields, story_power=encounter.get(story_companions.RECOMMENDED_POWER, 0))
    initialize_damage_random(battle)
    # 스토리 명령은 보상과 같은 계정 FP를 이미 연결한 상태다.
    charge_turn(battle, player, now)
    db.execute(
        "INSERT INTO game.battles(id,channel,data) VALUES (%s,%s,%s)", (bid, player["channel"], Jsonb(battle))
    )
    data.pop("spectatorResult", None)
    data.pop("spectatedBattleId", None)
    data.update(mode=game_states.PLAYER_IN_BATTLE, battleId=bid)
    return {"battleId": bid}


FINAL_GUILD_SCENE = "CS-GARAM-SC0375"
FINAL_GUILD_STEP = "guild"
OPTIONAL_EXPEDITION_LIMIT = 1
BORROWED_IDS = "borrowedPartyLoanIds"


def require_expedition_capacity(db, player, now, fields):
    """출발 전 실제 출전 가능한 대여원만 센다. 계약이나 선택 명단은 바꾸지 않는다."""
    if len(player["data"].get(BORROWED_IDS, [])) <= OPTIONAL_EXPEDITION_LIMIT:
        return
    from app.loan_formation import project_formation

    selected, _ = project_formation(db, player, now, fields)
    require(len(selected) <= OPTIONAL_EXPEDITION_LIMIT, rule_codes.PARTY_FORMATION_INVALID,
            "라온과 미레가 동행합니다. 현재 파티 편성에서 출전 가능한 대여원을 한 명 이하로 조정하세요.")


def act(db, player, field, body, now, fields=None):
    return ENGINE.execute(Context(player, db, field, fields, now), body, Venue.FIELD)


def _execute_graph(context: Context, body):
    data, player, db = context.data, context.player, context.db
    field, fields, now = context.field, context.fields, context.now
    require(data.get("achievementSeasonId") == story_confirmations.INITIAL_SEASON, rule_codes.STORY_LOCKED, "가람편 캐릭터가 필요합니다.")
    if body.action == arrival_payment.RETRY:
        arrival_payment.settle(db, player, now)
        return {}
    projected = view(data)
    require(
        projected.get("requestId") and projected["status"] != codes.COMPLETED,
        rule_codes.STORY_UNAVAILABLE,
        "실행 단계를 확인하세요.",
    )
    scene, graph, state, bindings = current(data, release())
    step = graph.steps[state.step_id]
    validate_request(projected, body, allow_legacy=True)
    region = projected.get("region")
    require_region(data, field, region)
    if projected.get(story_first_hunt.PROGRESS):
        if story_first_hunt.confirm(data, projected, body, player["id"]):
            story_first_hunt.equip_training_sword(db, player, body.requestId, now)
        return {}
    action = body.action
    if story_depot.MAZE in projected and "stage" not in projected[story_depot.MAZE]:
        story_depot.move(data, projected[story_depot.MAZE], action)
        return {}
    if (scene, state.step_id) in story_depot.ROUTES:
        require(data.get("lastMapId") == field["name"], STORY_POSITION, "창고 입구를 확인하세요.")
    if step["op"] == codes.CHOICE:
        require(action in {o["id"] for o in step["options"]}, rule_codes.INVALID_CHOICE, "선택지를 확인하세요.")
        advance(data, codes.EVENT_CHOICE, action)
    elif step["op"] == INSPECT:
        saved = data["garamPlayback"]
        findings = projected[FINDINGS]
        if action == FINISH_INSPECTION:
            require(projected.get("action") == FINISH_INSPECTION, INVALID_TARGET, "모든 단서를 먼저 조사하세요.")
            advance(data, APPROVED)
            saved.setdefault(EVIDENCE, {})[f"{scene}/{step['id']}"] = findings
            return {}
        require(action in step["targets"] and action not in findings, INVALID_TARGET, "조사 대상을 확인하세요.")
        sites = story_inspection_sites.inspection_sites(step, bindings)
        if sites and story_inspection_sites.select_visit(saved, sites, action, region[POSITION]):
            return {}
        finding = bindings["inspections"][action]["finding"]
        saved[FINDINGS] = {**findings, action: finding}
        return {"finding": finding}
    else:
        require(action == projected["action"], rule_codes.INVALID_ACTION, "현재 단계에 허용된 행동이 아닙니다.")
        if step["op"] == codes.BATTLE:
            return begin_battle(
                db, player, field, scene, state, story_journey.encounter_for_step(bindings, step), now, fields or {}
            )
        event = {
            codes.WAIT_INPUT: codes.EVENT_CONTINUE,
            codes.WAIT_ANIMATION: codes.EVENT_SHOWN,
        }.get(projected["status"], APPROVED)
        from app import story_grain
        if not story_grain.confirm_transport(data, scene, state.step_id, fields, now):
            return {}
        if scene == FINAL_GUILD_SCENE and state.step_id == FINAL_GUILD_STEP:
            require_expedition_capacity(db, player, now, fields)
        amount = arrival_payment.active_amount(data, scene, step, bindings)
        if amount:
            require(region and body.stepRequestId == projected["requestId"], rule_codes.STALE_STATE,
                    "도착 목표와 위치를 확인하세요.")
        advance(data, event, now=now)
        if amount:
            arrival_payment.settle(db, player, now, amount)
        story_first_hunt.begin(data, scene, state.step_id)
    return {}


def _settle_graph(data, battle, outcome):
    scene, graph, state, bindings = current(data, release())
    require(
        scene == battle["storySceneId"] and state.current_request_id == battle["storyRequest"],
        rule_codes.STORY_CHANGED,
        "전투와 이야기 진행 상태가 다릅니다.",
    )
    encounter = bindings["encounters"][graph.steps[state.step_id]["encounter"]]
    story_outcome = {
        game_states.BATTLE_WIN: codes.OUTCOME_VICTORY,
        game_states.BATTLE_LOSS: codes.OUTCOME_DEFEAT,
        game_states.BATTLE_SURRENDER: codes.OUTCOME_ESCAPE,
    }[outcome]
    advance(data, codes.EVENT_BATTLE, story_outcome)
    return encounter["returnPosition"]


def _execute_field_book(context: Context, body):
    return trace_story.act(
        context.data, body, context.now, db=context.db, player=context.player,
        field=context.field, fields=context.fields, begin_battle=begin_battle,
    )


def _execute_dedicated_story(context: Context, body):
    return field_story.act(
        context.db, context.player, context.field, body, context.now, context.fields,
        begin_battle=begin_battle,
    )


ENGINE = StoryEngine((
    Program(story_regions.GARAM, Venue.FIELD, _project_graph, _execute_graph, _settle_graph),
    Program(story_regions.TRACE, Venue.FIELD, lambda ctx: trace_story.view(ctx.data),
            _execute_field_book, trace_story.finish_encounter),
    *(Program(name, Venue.FIELD, lambda ctx: field_story.view(ctx.data),
              _execute_dedicated_story,
              field_story.finish) for name in story_fields.packs()),
    *(() if story_regions.SAENYEOK in story_fields.packs() else (
        Program(story_regions.SAENYEOK, Venue.LOBBY, lambda ctx: saenyeok_story.view(ctx.data),
            lambda ctx, body: saenyeok_story.act(ctx.data, body), session_allowed=saenyeok_story.session_allowed),)),
))


def finish_story_battle(data, battle, outcome, now):
    pos = ENGINE.settle(data, battle, outcome)
    scene = battle[BATTLE_SCENE]
    data.update(
        mode=game_states.PLAYER_FIELD,
        battleId=None,
        position=pos,
        lastPosition=pos,
        healthBattleEndedAt=now,
        lastResultVersion=2,
        lastResult={"battleId": battle["id"], "storySceneId": scene, "result": outcome,
                    "xp": 0, "coins": 0, "materials": []},
    )
    attach_final_action(data["lastResult"], battle, outcome)
    if outcome == game_states.BATTLE_LOSS:
        data.update(healthRecoveryPending=True, soloRecoveryAt=now)
    battle.update(status="FINISHED", result=outcome, finishedAt=now)
