"""장비·거래·공방 명령의 요청 대조와 소모·지급·저장 순서."""

from app import order_commands as orders
from app import postgres_game_city as city
from app import postgres_game_economy as economy
from app import postgres_game_workshop as workshop
from app import rule_codes, workshop_water
from app.application.player_view import snapshot
from app.application.world_access import require_season_action, replay_state, require_current_world
from app.application.receipts import RESULT, previous_command
from app.application import account_field_points
from app.application.sessions import lock_roster
from app.channel_jobs import database_time
from app.db import connect
from app.postgres_game_progression import study_knowledge
from app.domain.action_practice import practice
from app.learning_policy import policy_for, grant_skill, learn_from_battle
from app.order_commands import command_digest
from app.postgres_game_inventory import consume, equip
from app.repositories.commands import record_command
from app.repositories.players import append_state, save_progress
from app.rule_errors import require
from app.postgres_game_documents import citizenship_summary, VALID
from app.domain import facility_codes, game_states, raw_stock, story_regions
from app.domain.player import advance_player


LESSON_FACILITY = "iseulon-bookshop"
BOOKSHOP = "bookshop"
LITERACY = "literacy"
SKILLS = "skills"


WORKSHOP_CREATION = frozenset((workshop.ORDER, workshop.CITY_ORDER, workshop.REFINE))
WORKSHOP_CLAIMS = frozenset((orders.CLAIM, orders.CLAIM_REFINED, orders.CITY_CLAIM))


def check_workshop_access(player, operation, visited_city, now):
    """현장 확인을 거친 도시에서만 접수한다. 기존 계약 수령에는 시민권 갱신이 필요 없다."""
    if not player["data"].get(story_regions.OPEN_WORLD):
        return
    if operation not in WORKSHOP_CREATION and operation not in WORKSHOP_CLAIMS:
        return
    require_current_world(player)
    require(visited_city, rule_codes.FACILITY_ACCESS_REQUIRED, "도시 공방 입구를 방문하세요.", 403)
    if operation in WORKSHOP_CREATION:
        records = citizenship_summary(player, {}, now)["records"]
        require(any(row["cityId"] == visited_city and row["status"] == VALID for row in records),
                rule_codes.FACILITY_ACCESS_REQUIRED, "신규 계약에는 해당 도시의 시민권이 필요합니다.", 403)


def first_lesson(player, facility):
    """시설 입구와 세션을 확인한 뒤 최초 한 번만 습득한다. 기존 성장 기준과 자원은 유지한다."""
    data = player["data"]
    require_current_world(player)
    require(facility == LESSON_FACILITY, rule_codes.INVALID_STATE, "이슬온 서점에서만 수업을 받을 수 있습니다.", 403)
    learned = grant_skill(data, LITERACY, 0)
    return dict(skillId=LITERACY, level=data[SKILLS][LITERACY], learned=learned)


def execute(token, body, operation, cid=None, facility=None, fields=None, card=None):
    rid = str(body.requestId) if cid is None else workshop.CLAIM_PREFIX + str(cid)
    digest = command_digest(body, operation, rid, facility, card)
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        pid, data = player["id"], player["data"]
        prior = previous_command(db, pid, rid, digest, message="다른 요청에 사용한 ID입니다.")
        if prior:
            return replay_state(player, prior[RESULT])
        require(
            data.get("version") == body.expectedVersion, rule_codes.STALE_STATE, "플레이어 버전을 확인하세요."
        )
        require(
            not player["active"]
            and data.get("mode") == game_states.PLAYER_FIELD
            and not data.get("battleId"),
            rule_codes.INVALID_STATE,
            "기존 서버 접속을 종료한 필드 캐릭터가 필요합니다.",
        )
        state = snapshot(db, session, player)
        require(
            state["channelStatus"] == game_states.CHANNEL_OPEN,
            rule_codes.WORLD_UNAVAILABLE,
            "채널 상태를 확인하세요.",
        )
        now = database_time(db)
        require_season_action(player, now)
        result = {}
        visited_city = None
        if facility:
            service = facility_codes.GUILD if operation in (orders.MATERIAL_SALE, orders.CITIZENSHIP) else facility_codes.WORKSHOP
            if operation in (orders.BUY_CARD, orders.FIRST_LESSON, orders.STUDY, orders.PRACTICE):
                service = BOOKSHOP
            visited_city = city.visit(db, fields, player, facility, service)
        check_workshop_access(player, operation, visited_city, now)
        if facility:
            data["lastUserActivityAt"] = now
        if operation == orders.PRACTICE:
            result = practice(data, policy_for(data), pid, rid, body.actionId, body.sourceKind,
                              facility, body.eventId, body.moves)
        elif operation == orders.STUDY:
            result = study_knowledge(data, body.knowledgeId, body.targetLevel, facility)
        elif operation == orders.REVIEW_ACTION:
            result = learn_from_battle(data, pid, str(body.battleId), body.actionId)
        elif operation == orders.FIRST_LESSON:
            result = first_lesson(player, facility)
        elif operation in (orders.BUY_CARD, orders.USE_CARD):
            result = economy.card_command(db, player, body, card, facility, now)
            data["lastUserActivityAt"] = now
        elif operation == orders.BUY_WORKSHOP_WATER:
            result = workshop_water.purchase_water(player, facility, body)
        elif operation == orders.MATERIAL_SALE:
            result = economy.sell(db, player, facility, body, now, digest)
        elif operation == orders.CITIZENSHIP:
            result = economy.purchase(db, player, facility, body)
        elif facility and operation == workshop.REFINE:
            result = city.create_refining(db, player, facility, body, now)
        elif facility and operation == orders.CLAIM_REFINED:
            result = city.claim_refining(db, player, facility, cid, now)
        elif operation == orders.LOADOUT:
            equip(db, player, body, now)
        elif operation == orders.RAW_PROTECTION:
            require_current_world(player)
            try:
                raw_stock.set_protection(data, body.materialId, body.batchId, body.batchVersion,
                                         body.quantity, body.protected)
            except ValueError:
                require(False, rule_codes.STATE_CHANGED, "원물 배치와 보호 수량을 다시 확인하세요.")
        elif operation == orders.CONSUME:
            account_field_points.require_field_action(db, player, now)
            consume(data, body.itemId, player["channel"], now, rid, field=(fields or {}).get(state["location"]["mapId"]))
        elif cid is not None:
            result = workshop.claim(
                db, player, getattr(body, "kind", "refining"), str(cid), now, facility or workshop.FACILITY
            )
        else:
            result = workshop.create(db, player, body, now, facility or workshop.FACILITY)
        advance_player(player)
        save_progress(db, pid, data)
        if facility or card:
            result = dict(receipt=result)
        result["state"] = snapshot(db, session, player)
        result.update(ok=True, requestId=rid, version=data["version"], cursor=player["head"])
        record_command(db, pid, rid, digest, result, now)
        append_state(db, player, result["state"], now)
        return result
