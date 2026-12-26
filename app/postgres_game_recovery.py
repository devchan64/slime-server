"""필드 휴식과 응급처치. 정산 시각과 HP를 같은 트랜잭션에서 저장한다."""
from slime_core.vitality import maximum_health, reached_recovery_threshold
from app import rule_codes
from slime_core import game_states
from psycopg.types.json import Jsonb

from app.player_rest import rested, settle as settle
from app.postgres_game_inventory import catalog, debit
from app.rule_errors import require
from slime_core.health_precision import read_health_hundredths, write_health_hundredths
from slime_core.player_precision import read_attribute_hundredths


def rest(db, player, fields, now, start):
    data = player["data"]
    require(data["mode"] == game_states.PLAYER_FIELD, rule_codes.INVALID_STATE, "필드에서만 휴식할 수 있습니다.")
    if start:
        row = db.execute("SELECT data->>'status' AS status FROM game.channels WHERE id=%s FOR UPDATE",
                         (player["channel"],)).fetchone()
        require(row and row["status"] == game_states.CHANNEL_OPEN, rule_codes.CHANNEL_CLOSED, "열린 채널을 확인하세요.")
        require(data.get("lastMapId") in fields, rule_codes.WORLD_UNAVAILABLE, "휴식 맵을 확인하세요.")
        data.setdefault("fieldRestSettledAt", now)
        data.setdefault("fieldRestStartedAt", now)
    else:
        data.pop("fieldRestStartedAt", None)
        if not data.get("townRecoveryMapId"):
            data.pop("fieldRestSettledAt", None)
    data["lastUserActivityAt"] = now
    ids = data.get("borrowedPartyLoanIds", [])
    if ids:
        loans = db.execute("""SELECT id, health_state FROM game.player_loans
            WHERE borrower_account_id=%s AND id=ANY(%s) AND expires_at>%s ORDER BY id FOR UPDATE""",
            (player["id"], ids, now)).fetchall()
        for loan in loans:
            health = loan["health_state"]
            if not health or health.get("battleId"):
                continue
            health = rested(health, player, now, fields)
            for key in ("fieldRestStartedAt", "fieldRestSettledAt"):
                if start:
                    health[key] = now
                else:
                    health.pop(key, None)
            health.update(position=data["position"], lastMapId=data["lastMapId"])
            db.execute("UPDATE game.player_loans SET health_state=%s WHERE id=%s", (Jsonb(health), loan["id"]))


def first_aid(data, batch_id):
    policy = catalog()["firstAid"]
    require(data["mode"] == game_states.PLAYER_FIELD and not data.get("fieldRestStartedAt"),
            rule_codes.INVALID_STATE, "필드에서 휴식을 끝낸 후 응급처치를 사용하세요.")
    skills = data.get("skills", {})
    require(skills.get("first_aid", 0) >= policy["minimumUseLevel"]
            and skills.get("literacy", 0) >= policy["literacyRequired"],
            rule_codes.FIRST_AID_SKILL_REQUIRED, "응급처치와 문해 레벨을 확인하세요.")
    key, count = policy["consumableId"], policy["consumedOnSuccess"]
    maximum = maximum_health(read_attribute_hundredths(data, "body"))
    health = read_health_hundredths(data)
    require(health < maximum * 100, rule_codes.HEALTH_ALREADY_FULL, "이미 최대 HP입니다.")
    bonus = 0
    if batch_id is None:
        require(data.get("consumables", {}).get(key, 0) >= count,
                rule_codes.FIRST_AID_REAGENT_REQUIRED, "붕대가 부족합니다.")
        debit(data, "consumables", key, count)
    else:
        batches = data.get("productionBatches", [])
        batch = next((b for b in batches if b["batchId"] == batch_id), None)
        product = batch and batch["productionResult"]
        require(product and product["usage"] == "consumable" and product["productId"] == key
                and batch["quantity"] >= count, rule_codes.FIRST_AID_REAGENT_REQUIRED, "붕대 배치를 확인하세요.")
        bonus = product["performance"].get("first_aid_bonus_hp")
        require(type(bonus) is int and bonus >= 0, rule_codes.INVALID_STATE, "붕대 성능을 확인하세요.")
        batch["quantity"] -= count
        if not batch["quantity"]:
            batches.remove(batch)
    write_health_hundredths(data, health + 100 * (policy["restorationHp"] + bonus), maximum)
    if reached_recovery_threshold(data, maximum):
        data["healthRecoveryPending"] = False
        data.pop("soloRecoveryAt", None)


def sync_town(data, fields, now):
    location = data.get("lastMapId")
    town = location if (fields.get(location, {}).get("town") and data.get("mode") == game_states.PLAYER_FIELD
                        and not data.get("battleId")) else None
    if data.get("townRecoveryMapId") == town:
        return False
    if data.pop("townRecoveryMapId", None):
        data.pop("fieldRestStartedAt", None)
        data.pop("fieldRestSettledAt", None)
    if town:
        data["townRecoveryMapId"] = town
        data.setdefault("fieldRestSettledAt", now)
    return True
