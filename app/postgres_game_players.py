"""기존 플레이어를 자체 운영 세션에 연결한다. 기존 월드의 실행 상태는 변경하지 않는다."""
from typing import Literal

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, ConfigDict, Field

from app.postgres_game_documents import citizenship_summary, permit_summary
from app.db import connect
from app.postgres_game_points import FP_MAX
from slime_core.health_precision import read_health_hundredths
from slime_core.player_precision import read_attribute_hundredths
from app.postgres_game_inventory import bag, catalog
from app.postgres_game_loan_presence import touch_borrower
from app.postgres_game_story import view as story_view
from app.postgres_game_combat import BATTLE_GUIDANCE, BATTLE_REVIEW, FORMAT, compatible_battle, public_battle
from app.postgres_game_battle_view import restore_result
from app.field_monster_view import project_field_monster
from app.postgres_accounts import authenticate
from app.postgres_auth_api import bearer
from app.rule_errors import require

router = APIRouter()


def access_token(authorization: str = Header(default="")):
    return bearer(authorization)


def lock_session(db, token):
    session = authenticate(db, token)
    owner = session["user_id"]
    db.execute("SELECT account_id FROM game_auth.accounts WHERE account_id=%s FOR UPDATE", (owner,))
    db.execute("SELECT account_id FROM game_auth.sessions WHERE account_id=%s FOR UPDATE", (owner,))
    return authenticate(db, token)


def lock_roster(db, token):
    return selected_roster(db, lock_session(db, token))


def selected_roster(db, session):
    owner = session["user_id"]
    rows = db.execute("""
        SELECT p.id,p.data,p.channel,p.epoch,p.head,p.active,p.seen,s.season_id,s.selected,a.open_world_player_id
        FROM game.cognito_players a
        JOIN game.players p ON p.id=a.player_id OR p.id IN
            (SELECT player_id FROM game.story_characters WHERE owner_id=a.player_id)
        LEFT JOIN game.story_characters s ON s.player_id=p.id
        WHERE a.player_id=%s AND (s.owner_id IS NULL OR s.owner_id=a.player_id)
          AND NOT EXISTS (SELECT 1 FROM game.cognito_players b
                          WHERE b.player_id=p.id AND b.player_id<>a.player_id)
        ORDER BY p.id FOR UPDATE OF p""", (owner,)).fetchall()
    current = next((r for r in rows if r["selected"]), None)
    if current is None:
        current = next((r for r in rows if r["id"] == owner), None)
    characters = []
    for row in rows:
        data = row["data"]
        if not isinstance(data, dict) or not data.get("name"):
            continue
        season = data.get("achievementSeasonId")
        if not isinstance(season, str) or not season:
            continue
        if data.get("openWorldOnly"):
            if row["open_world_player_id"] != row["id"] or row["season_id"] != "@world":
                continue
        elif row["season_id"] not in (None, season) or season.startswith("@"):
            continue
        characters.append(row)
    require(current in characters, "PLAYER_REQUIRED", "현재 선택된 기존 플레이어가 필요합니다.")
    touch_borrower(db, current)
    return session, current, characters


@router.get("/v1/auth/me")
def me(token=Depends(access_token)):
    with connect() as db:
        session = lock_session(db, token)
        selected = db.execute("SELECT player_id FROM game.story_characters WHERE owner_id=%s AND selected",
                              (session["user_id"],)).fetchone()
        if selected:
            session, player, _ = lock_roster(db, token)
            session["user_id"] = player["id"]
        return dict(ok=True, **session)


@router.get("/v2/players/me")
def profile(token=Depends(access_token)):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        return dict(ok=True, playerId=player["id"], nickname=player["data"]["name"])


@router.get("/v2/players/me/story-characters")
def roster(token=Depends(access_token)):
    with connect() as db:
        session, current, rows = lock_roster(db, token)
        return dict(playerId=current["id"], generation=session["generation"], characters=[
            dict(characterId=r["id"], seasonId="open_world" if r["data"].get("openWorldOnly")
                 else r["data"]["achievementSeasonId"], name=r["data"]["name"],
                 selected=r == current, created=True, worldBound=r["open_world_player_id"] == r["id"])
            for r in rows])


class Selection(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    fromPlayerId: str
    generation: int = Field(gt=0)
    seasonId: str
    mode: Literal["SEASON"]
    nickname: None = None


@router.post("/v2/players/me/story-characters")
def select(body: Selection, token=Depends(access_token)):
    with connect() as db:
        session, current, rows = lock_roster(db, token)
        require(body.fromPlayerId == current["id"] and body.generation == session["generation"],
                "SESSION_EXPIRED", "선택한 플레이어가 변경되었습니다.", 409)
        matches = [r for r in rows if not r["data"].get("openWorldOnly")
                   and r["data"]["achievementSeasonId"] == body.seasonId]
        require(len(matches) == 1, "PLAYER_REQUIRED", "선택 가능한 기존 시즌 플레이어가 없습니다.")
        target = matches[0]
        if target != current:
            require(not current["data"].get("battleId") and not target["data"].get("battleId"),
                    "PLAYER_BUSY", "전투를 마친 뒤 캐릭터를 변경하세요.")
            require(not current["active"] and not target["active"] and not current["data"].get("openWorldOnly"),
                    "PLAYER_BUSY", "기존 월드 세션이 종료된 뒤 시즌을 변경하세요.")
            switch_selection(db, session, target)
        return dict(user_id=target["id"], generation=session["generation"])


@router.get("/v1/game/state")
def state(token=Depends(access_token)):
    """현재 캐릭터가 속한 채널의 읽기 전용 상태만 제공한다."""
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        return snapshot(db, session, player)


def material_label(*values):
    """마지막 후보는 비어 있지 않은 재료 ID 또는 검증된 이름이다."""
    return next(value.strip() for value in values if isinstance(value, str) and value.strip())


def report_materials(entries, *, distribution=False):
    """저장한 수량과 분배 이력은 유지하고 응답 사본에만 재료명을 붙인다."""
    rows = []
    for item in entries or []:
        if not isinstance(item, dict):
            continue
        key = item.get("materialId")
        if not isinstance(key, str) or not key.strip() or "quantity" not in item:
            continue
        spec = catalog()["materials"].get(key, {})
        saved = item.get("nameTranslations")
        if not isinstance(saved, dict):
            saved = {}
        ko = material_label(spec.get("name"), saved.get("ko"), item.get("name"), saved.get("en"), key)
        en = material_label(spec.get("englishName"), saved.get("en"), ko)
        row = dict(materialId=key, quantity=item["quantity"], name=ko, nameTranslations=dict(ko=ko, en=en))
        if distribution:
            row.update(mineQuantity=item.get("mineQuantity", 0), recipients=item.get("recipients") or [],
                       allocations=item.get("allocations") or [])
        rows.append(row)
    return rows


def report_loot(last):
    result = dict(materials=report_materials(last.get("materials")))
    if "lostMaterials" in last:
        result["lostMaterials"] = report_materials(last["lostMaterials"])
    distribution = last.get("rewardDistribution")
    if isinstance(distribution, dict):
        result["rewardDistribution"] = dict(distribution, materials=report_materials(
            distribution.get("materials"), distribution=True))
    return result


def snapshot(db, session, player):
    from app.postgres_game_achievements import skill_definitions

    row = db.execute("""SELECT d.address,d.map_definition_id,c.data
        FROM game.channels c JOIN game.channel_directory d ON d.channel_id=c.id
        WHERE c.id=%s AND c.data->>'mapDefinitionId'=d.map_definition_id""",
        (player["channel"],)).fetchone()
    require(row and isinstance(row["data"].get("monsters"), list) and "format" not in row["data"],
            "WORLD_UNAVAILABLE", "현재 채널의 월드 초기화가 필요합니다.")
    world = row["data"]
    data = player["data"]
    me = {key: data[key] for key in ("name", "mode", "position", "hp", "fp", "coins", "version", "attributes", "cp", "sp",
                                     "achievementSeasonId", "lastMapId", "fieldFacing", "healthRecoveryPending", "lastPartyDisband", "costumeAppearance") if key in data}
    from app.postgres_game_inventory import catalog
    from app.channel_jobs import database_time
    from app.postgres_game_field import runtime_fields
    now = database_time(db)
    map_id = row["map_definition_id"]
    fields = runtime_fields()
    field = fields.get(map_id, {})
    view = dict(field.get("view", {}))
    if view:
        labels = field["worldV2"]["nameTranslations"]
        view.update(name=labels["ko"], nameTranslations=labels)
    if "fp" in data:
        me["fpMax"] = FP_MAX
    if "hp" in data and "body" in data.get("attributes", {}):
        maximum = 5 + read_attribute_hundredths(data, "body") * 5 // 100
        health = read_health_hundredths(data)
        me.update(maxHp=maximum, healthDepleted=health <= 0, healthFull=health >= maximum * 100)
    me.update(lastMapId=data.get("lastMapId", map_id), lastPosition=data.get("lastPosition", data.get("position")),
              xp=data.get("xp", 0), cpGeneral=data.get("cpGeneral", data.get("cp", 0)),
              cpSeasonal=data.get("cpSeasonal", 0), requiresStartSpawn=data.get("requiresStartSpawn", False),
              storyScriptVersion=2, storyProloguePending=data.get("storyProloguePending", False))
    if "personalMarkers" in data:
        me["personalMarkers"] = [{k: m[k] for k in ("id","mapId","kind","position","createdAt","expiresAt")}
                                 for m in data["personalMarkers"]
                                 if m["mapId"] == player["channel"] and m["createdAt"] <= now < m["expiresAt"]]
    settled = data.get("fieldRestSettledAt")
    me["fieldRest"] = dict(active=data.get("fieldRestStartedAt") is not None,
                           automatic=bool(data.get("townRecoveryMapId")), startedAt=data.get("fieldRestStartedAt"),
                           nextRecoveryAt=None if settled is None else settled + 60)
    rest_field = fields.get(data.get("lastMapId", map_id))
    if rest_field and rest_field.get("spawn") and data.get("position") and "body" in data.get("attributes", {}):
        from app.postgres_game_guild import recovery_hundredths
        me["fieldRest"]["recoveryPerMinute"] = recovery_hundredths(
            read_attribute_hundredths(data, "body"), rest_field, data["position"]
        ) / 100
    me.update(automaticPattern=data.get("automaticPattern"), skills=data.get("skills", {}), battleSkillLoadout=data.get("battleSkillLoadout", []),
              battleSkillSlotLimit=catalog()["skillIndex"]["loadoutLimit"])
    definitions = skill_definitions()
    me.update(skillDefinitions={key: definitions[key] for key in me["skills"] if key in definitions})
    from app.postgres_game_economy import permit_payment_options
    permit_options = permit_payment_options(field, data)
    if permit_options is not None:
        me["travelerPayment"] = permit_options
    me["citizenshipSummary"] = citizenship_summary(player, fields, now)
    me["travelerPermitSummary"] = permit_summary(player, fields, now)
    me.update(id=player["id"], nickname=data["name"], bag=bag(data), storyPrologue=story_view(data, fields, db=db))
    me["bag"]["unknownWeightQuantity"] += len(me["travelerPermitSummary"]["records"])
    if data.get("achievementSeasonId") == "initial":
        me["protagonistNames"] = (dict(ko=data["name"], en=data["name"]) if data.get("openWorldOnly")
                                  else dict(ko="가람", en="Garam"))
        me["storyProloguePending"] = me["storyProloguePending"] and me["storyPrologue"].get("sceneId") == "opening"
    party = world.get("parties", {}).get(data.get("partyId"))
    if party and player["id"] in party["members"]:
        party = {key: party[key] for key in ("id", "leader", "members")}
    else:
        party = None
    members = []
    if party:
        rows = db.execute("""SELECT id,data->>'name' AS name,data->>'mode' AS mode,
                             data->'position' AS position FROM game.players
                             WHERE channel=%s AND id=ANY(%s) AND data->>'partyId'=%s
                             ORDER BY id""", (player["channel"], party["members"], party["id"])).fetchall()
        members = [row for row in rows if row["name"] and row["position"] and row["mode"] != "LOBBY"]
    me.update(partyId=data.get("partyId"), borrowedPartyLoanIds=data.get("borrowedPartyLoanIds", []))
    battle = None
    if data.get("mode") == "IN_BATTLE" and data.get("battleId"):
        record = db.execute("SELECT data FROM game.battles WHERE id=%s AND channel=%s",
                            (data["battleId"], player["channel"])).fetchone()
        current = record and compatible_battle(db, player, world, record["data"])
        require(current and current.get("id") == data["battleId"] and player["id"] in current.get("participants", []),
                BATTLE_REVIEW, BATTLE_GUIDANCE)
        battle = public_battle(current, player["id"], data["name"])
    result = None
    last = data.get("lastResult")
    if isinstance(last, dict):
        result = {key: last[key] for key in ("battleId", "storySceneId", "finalAction", "result", "xp", "coins") if key in last}
        if (data.get("lastResultVersion", 1) == 1 and isinstance(last.get("battleId"), str)
                and last["battleId"] and ("storySceneId" not in last or "finalAction" not in last)):
            # 이전 채널에서 끝난 전투도 ID와 참가자로 검증한다. 저장 원본은 변경하지 않는다.
            finished = db.execute("SELECT data FROM game.battles WHERE id=%s", (last["battleId"],)).fetchone()
            if finished and isinstance(finished["data"], dict) and finished["data"].get("format") == FORMAT:
                restore_result(result, finished["data"], player["id"])
        result.update(report_loot(last))
    visible = [project_field_monster(m) for m in world["monsters"]
               if m["state"] != "COOLDOWN"] if data.get("mode") == "FIELD" else []
    room = "battle:" + battle["id"] if battle else "map:" + player["channel"]
    location = dict(id=room, kind="BATTLE" if battle else "FIELD", mapId=row["map_definition_id"],
                    chatRoomId=room, roomReady=bool(battle or data.get("mode") == "FIELD"))
    from app.postgres_game_spectating import spectator_state
    spectator = spectator_state(db, player, world, visible, me)
    reservation = next(({k:r[k] for k in ("id","monsterId","members","ready","deadline") if k in r}
                        for r in world.get("reservations",{}).values() if player["id"] in r["members"]), None)
    me.update(lastResult=result, battleId=battle["id"] if battle else None)
    invitations = [{k: i[k] for k in ("id", "from", "partyId", "expires") if k in i}
                   for i in world.get("invitations", []) if i.get("to") == player["id"]
                   and i.get("expires", 0) > now and i.get("partyId") in world.get("parties", {})]
    return dict(protocolVersion=2, serverTime=now, map=view, messages=[], reservation=reservation,
                location=location, party=party, members=members, invitations=invitations, **spectator,
                generation=session["generation"], epoch=player["epoch"], cursor=player["head"],
                me=me, channel=dict(id=player["channel"], address=row["address"],
                                    mapDefinitionId=row["map_definition_id"]),
                channelStatus=world["status"], version=world["version"], monsters=visible, battle=battle, lastResult=result)


def live_session(db, pid, generation):
    session = db.execute("""SELECT a.account_id AS user_id,a.generation FROM game_auth.accounts a
        JOIN game_auth.sessions s USING(account_id,generation)
        LEFT JOIN game.story_characters r ON r.owner_id=a.account_id AND r.selected
        WHERE coalesce(r.player_id,a.account_id)=%s AND a.generation=%s AND a.enabled
          AND s.expires_at>clock_timestamp() FOR SHARE OF a,s""", (pid, generation)).fetchone()
    require(session, "SESSION_EXPIRED", "다시 로그인하세요.", 401)
    return session


class WorldDeletion(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    fromPlayerId: str = Field(min_length=1, max_length=128)
    generation: int = Field(gt=0)
    characterId: str = Field(min_length=1, max_length=128)
    confirmation: str = Field(min_length=1, max_length=20)


@router.post("/v2/players/me/story-characters/open-world/delete")
def delete_world_character(body: WorldDeletion, token=Depends(access_token)):
    from psycopg.types.json import Jsonb
    from app.channel_jobs import database_time

    with connect() as db:
        session, current, rows = lock_roster(db, token)
        owner = session["user_id"]
        target = body.characterId
        require((current["id"], session["generation"]) == (body.fromPlayerId, body.generation),
                "SESSION_EXPIRED", "선택한 플레이어가 변경되었습니다.", 409)
        world = next((r for r in rows if r["id"] == target and r["season_id"] == "@world"), None)
        require(world and target != owner and world["open_world_player_id"] == target,
                "STATE_CHANGED", "삭제 대상이 변경되었습니다.", 409)
        data = world["data"]
        require(data.get("openWorldOnly") is True and data["name"] == body.confirmation,
                "INVALID_STATE", "삭제할 오픈월드 캐릭터 이름을 확인하세요.")
        require(not world["active"] and not data.get("battleId") and not data.get("partyId"),
                "INVALID_STATE", "기존 세션과 전투, 파티를 종료한 뒤 삭제하세요.")
        now = database_time(db)
        loan = db.execute("""SELECT 1 FROM game.player_loans WHERE
            (source_player_id=%s OR borrower_account_id=%s) AND expires_at>%s""",
            (target, target, now)).fetchone()
        require(not loan, "INVALID_STATE", "대여가 종료된 뒤 삭제하세요.")
        if current == world:
            source = [r for r in rows if not r["data"].get("openWorldOnly")
                      and r["data"]["achievementSeasonId"] == data.get("fpSourceSeason")]
            require(len(source) == 1 and not source[0]["active"] and not source[0]["data"].get("battleId"),
                    "INVALID_STATE", "복귀할 시즌 캐릭터를 확인하세요.")
            current = source[0]
            fp = ("fp", "fpLoginDate", "fpUpdatedAt", "fpPrecisionPolicyVersion", "fpFractionHundredths")
            db.execute("UPDATE game.players SET data=data || %s WHERE id=%s",
                       (Jsonb({k:data[k] for k in fp if k in data}), current["id"]))
            switch_selection(db, session, current)
        db.execute("DELETE FROM game.guild_recruitments WHERE owner_player_id=%s", (target,))
        db.execute("""UPDATE game.players SET data=(data-'openWorldOnly') || %s WHERE id=%s""",
                   (Jsonb(dict(name=None, deletedAt=now)), target))
        archived = db.execute("""UPDATE game.story_characters SET season_id='@deleted:' || player_id
            WHERE owner_id=%s AND player_id=%s AND season_id='@world' AND NOT selected""", (owner,target))
        cleared = db.execute("""UPDATE game.cognito_players SET open_world_player_id=NULL
            WHERE player_id=%s AND open_world_player_id=%s""", (owner,target))
        require(archived.rowcount == cleared.rowcount == 1, "STATE_CHANGED", "캐릭터 상태가 변경되었습니다.", 409)
        return dict(user_id=current["id"], generation=session["generation"])


def switch_selection(db, session, target):
    owner = session["user_id"]
    db.execute("UPDATE game.story_characters SET selected=false WHERE owner_id=%s AND selected", (owner,))
    if target["season_id"] is not None:
        changed = db.execute("""UPDATE game.story_characters SET selected=true
            WHERE owner_id=%s AND player_id=%s""", (owner, target["id"]))
        require(changed.rowcount == 1, "PLAYER_REQUIRED", "캐릭터 등록을 확인하세요.")
    db.execute("UPDATE game_auth.accounts SET generation=generation+1 WHERE account_id=%s", (owner,))
    db.execute("UPDATE game_auth.sessions SET generation=generation+1 WHERE account_id=%s", (owner,))
    session["generation"] += 1
