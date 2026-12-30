"""장비·거래·공방 명령의 요청 대조와 소모·지급·저장 순서."""

from app import order_commands as orders
from app import postgres_game_city as city
from app import postgres_game_economy as economy
from app import postgres_game_workshop as workshop
from app import rule_codes
from app.application.player_view import snapshot
from app.application.receipts import RESULT, previous_command
from app.application import account_field_points
from app.application.sessions import lock_roster
from app.channel_jobs import database_time
from app.db import connect
from app.order_commands import command_digest
from app.postgres_game_inventory import consume, equip
from app.repositories.commands import record_command
from app.repositories.players import append_state, save_progress
from app.rule_errors import require
from app.domain import game_states
from app.domain.player import advance_player


def execute(token, body, operation, cid=None, facility=None, fields=None, card=None):
    rid = str(body.requestId) if cid is None else workshop.CLAIM_PREFIX + str(cid)
    digest = command_digest(body, operation, rid, facility, card)
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        pid, data = player["id"], player["data"]
        prior = previous_command(db, pid, rid, digest, message="다른 요청에 사용한 ID입니다.")
        if prior:
            return prior[RESULT]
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
        result = {}
        if facility:
            service = "guild" if operation in (orders.MATERIAL_SALE, orders.CITIZENSHIP) else "workshop"
            if operation == orders.BUY_CARD:
                service = "bookshop"
            city.visit(db, fields, player, facility, service)
            data["lastUserActivityAt"] = now
        if operation in (orders.BUY_CARD, orders.USE_CARD):
            result = economy.card_command(db, player, body, card, facility, now)
            data["lastUserActivityAt"] = now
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
        elif operation == orders.CONSUME:
            account_field_points.require_field_action(db, player, now)
            consume(data, body.itemId, player["channel"], now, rid)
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
