"""조우와 전투 요청의 중복 확인, 잠금, 실행, 응답 저장을 순서대로 처리한다."""
from app import world_fields

import hashlib

from app import rule_codes
from app.application import account_field_points
from app.application.battle_turn import engage, perform, persist_battle, toggle_auto
from app.application.player_events import publish
from app.application.world_access import require_season_action, replay_state
from app.application.receipts import RESULT, previous_command
from app.application.sessions import lock_roster
from app.channel_jobs import database_time
from app.db import connect
from app.postgres_game_combat import BATTLE_GUIDANCE, BATTLE_REVIEW, compatible_battle
from app.postgres_game_inventory import catalog
from app.postgres_game_tactics import available_battle_actions, capture_tactics
from app.domain.battle_skills import SKILL_ID
from app.domain.swordplay import BODY_GUARD
from app.longsword_identifiers import BATTLE_ACTION_LOADOUT, BATTLE_SKILL_LOADOUT
from app.domain.field_encounter import find_monster, in_engage_range
from app.repositories.commands import record_command
from app.rule_errors import require
from app.domain import game_states

ACTION_IDS = "actionIds"
ACTION = "action"
ACTION_DEFAULTS = (("actionId", None), ("endTurn", True), ("enabled", None))


def command_digest(body, kind: str) -> str:
    """행동력 도입 전 요청과 같은 해시가 되도록 기본 동작 필드만 제외한다."""
    exclude = {}
    if kind == game_states.COMMAND_LOADOUT and body.actionIds is None:
        exclude[ACTION_IDS] = True
    if kind == game_states.COMMAND_BATTLE:
        exclude[ACTION] = {key for key, value in ACTION_DEFAULTS if getattr(body.action, key) == value}
    return hashlib.sha256((kind + ":" + body.model_dump_json(exclude=exclude)).encode()).hexdigest()


def configure_skills(data, body, kind):
    require(
        data.get("mode") in (game_states.PLAYER_LOBBY, game_states.PLAYER_FIELD) and not data.get("battleId"),
        rule_codes.INVALID_STATE,
        "전투 중에는 슬롯과 패턴을 변경할 수 없습니다.",
    )
    require(data["version"] == body.expectedVersion, rule_codes.STALE_STATE, "플레이어 버전을 확인하세요.")
    if kind == game_states.COMMAND_PATTERN:
        if body.pattern is None:
            data.pop("automaticPattern", None)
        else:
            preview = {"equipment": data.get("equipmentLoadout") or {"slots": {}}}
            capture_tactics(preview, data)
            require(
                all(
                    r.actionId is None or r.actionId in preview["battleSkillActions"]
                    for r in body.pattern.rules
                ),
                rule_codes.SKILL_ACTION_UNAVAILABLE,
                "습득 레벨과 전투 슬롯을 충족한 행동만 지정하세요.",
            )
            data["automaticPattern"] = body.pattern.model_dump()
    else:
        index = catalog()["skillIndex"]
        ids = body.skillIds
        require(
            len(set(ids)) == len(ids) <= index["loadoutLimit"]
            and all(k in index["includes"]["skills"] and k in data.get("skills", {}) for k in ids),
            rule_codes.INVALID_SKILL_LOADOUT,
            "보유 스킬만 슬롯 한도 내에서 중복 없이 지정하세요.",
        )
        if body.actionIds is not None:
            selected = body.actionIds
            available = available_battle_actions(data)
            require(
                len(set(selected)) == len(selected) <= index["loadoutLimit"]
                and all(key != BODY_GUARD and key in available for key in selected)
                and list(dict.fromkeys(available[key][SKILL_ID] for key in selected)) == ids,
                rule_codes.INVALID_SKILL_LOADOUT,
                "습득한 전투 액션을 슬롯 한도 내에서 중복 없이 지정하세요.",
            )
            data[BATTLE_ACTION_LOADOUT] = selected
        else:
            require(BATTLE_ACTION_LOADOUT not in data, rule_codes.INVALID_SKILL_LOADOUT,
                    "액션을 장착한 캐릭터는 액션 목록으로 변경하세요.")
        data[BATTLE_SKILL_LOADOUT] = ids


def reserve_solo(db, player, field, world, body, now, fields):
    data = player["data"]
    require(
        data.get("mode") == game_states.PLAYER_FIELD and data.get("position"),
        rule_codes.INVALID_STATE,
        "필드에서 조우하세요.",
    )
    require(data["version"] == body.expectedVersion, rule_codes.STALE_STATE, "플레이어 버전을 확인하세요.")
    monster = find_monster(world, body.monsterId)
    require(
        monster and in_engage_range(data, monster),
        rule_codes.OUT_OF_RANGE,
        "인접한 몬스터를 선택하세요.",
    )
    battle = engage(db, player, field, world, monster, now, fields)
    return battle


def apply_action(db, session, player, field, world, body, now):
    pid, data = player["id"], player["data"]
    action = body.action
    require(
        data.get("mode") == game_states.PLAYER_IN_BATTLE and data.get("battleId") == str(action.battleId),
        rule_codes.NOT_FOUND,
        "참가 중인 전투가 없습니다.",
        404,
    )
    record = db.execute(
        "SELECT data FROM game.battles WHERE id=%s AND channel=%s FOR UPDATE",
        (data["battleId"], player["channel"]),
    ).fetchone()
    battle = record and compatible_battle(db, player, world, record["data"], field)
    require(
        battle
        and pid in battle["participants"]
        and battle["id"] == data["battleId"]
        and battle["status"] in (game_states.BATTLE_ACTIVE, game_states.BATTLE_PREPARING)
        and battle["mapId"] == field["name"],
        BATTLE_REVIEW,
        BATTLE_GUIDANCE,
    )
    require(battle["version"] == body.expectedVersion, rule_codes.STALE_STATE, "전투 버전을 확인하세요.")
    if action.type == game_states.ACTION_READY:
        account_field_points.require_field_action(db, player, now)
    if len(battle["participants"]) > 1:
        from app.postgres_game_coop import command

        command(db, player, field, world, battle, action, now)
    elif action.type == game_states.ACTION_AUTO_PLAY:
        toggle_auto(db, player, session, battle, action, now)
        outcome = None
    else:
        require(action.enabled is None, rule_codes.INVALID_ACTION, "자동전투 설정을 확인하세요.")
        require(
            not battle.get("autoPlay") or action.type == game_states.SURRENDER_ACTION,
            rule_codes.AUTOMATIC_PLAY_ACTIVE,
            "자동전투를 먼저 끄세요.",
        )
        outcome = perform(db, player, field, world, battle, action, now)
    if len(battle["participants"]) == 1:
        persist_battle(db, player, field, world, battle, now, outcome)
    return battle


def execute(body, fields, token, kind):
    """같은 요청은 최초 응답을 반환한다. 새 요청은 상태·이벤트·영수증을 함께 저장한다."""
    rid = str(body.requestId)
    digest = command_digest(body, kind)
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        pid, data = player["id"], player["data"]
        prior = previous_command(db, pid, rid, digest, kind=kind)
        if prior:
            return replay_state(player, prior[RESULT])
        require(not player["active"], rule_codes.PLAYER_BUSY, "기존 서버 접속을 종료하세요.")
        row = db.execute(
            """SELECT c.data,d.map_definition_id FROM game.channels c
            JOIN game.channel_directory d ON d.channel_id=c.id AND d.map_definition_id=c.data->>'mapDefinitionId'
            WHERE c.id=%s FOR UPDATE OF c""",
            (player["channel"],),
        ).fetchone()
        fields = world_fields.for_player(fields, data)
        field = row and fields.get(row["map_definition_id"])
        require(
            field and row["data"].get("status") == game_states.CHANNEL_OPEN,
            rule_codes.WORLD_UNAVAILABLE,
            "필드를 확인하세요.",
        )
        world = row["data"]
        now = database_time(db)
        require_season_action(player, now)
        if kind in (game_states.COMMAND_RESERVE, game_states.COMMAND_READY):
            account_field_points.require_field_action(db, player, now)
        battle = reservation_id = None
        if kind in (game_states.COMMAND_READY, game_states.COMMAND_CANCEL) or (
            kind == game_states.COMMAND_RESERVE and data.get("partyId")
        ):
            from app.postgres_game_coop import reservation

            battle, reservation_id = reservation(db, player, field, world, body, kind, now)
        elif kind in (game_states.COMMAND_LOADOUT, game_states.COMMAND_PATTERN):
            configure_skills(data, body, kind)
        elif kind == game_states.COMMAND_RESERVE:
            battle = reserve_solo(db, player, field, world, body, now, fields)
        else:
            battle = apply_action(db, session, player, field, world, body, now)
        state = publish(db, session, player, now)
        result = dict(
            state=state, ok=True, kind=kind, requestId=rid, version=data["version"], cursor=player["head"]
        )
        if reservation_id:
            result["reservationId"] = reservation_id
        if battle:
            result.update(battleId=battle["id"], battleVersion=battle["version"], result=battle.get("result"))
        record_command(db, pid, rid, digest, result, now)
        return result
