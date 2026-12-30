"""계약 시점의 성장과 현재 체력으로 대여 동료의 참가 여부를 판정한다."""

from app.domain import facility_codes
from app.domain import achievement_codes
from functools import lru_cache

import yaml

from slime_engine.costs import BASIS_POINTS

from app import rule_codes
from app.content_release import collect
from app.player_rest import rested
from app.rule_errors import require
from app.domain import game_states, story_regions, world_channels
from app.domain.health_precision import read_health_hundredths

LOAN_TOLERANCE = "toleranceBasisPoints"
SNAPSHOT_COMPARISON = "snapshot"
NOVICE = "guild:novice"


@lru_cache(maxsize=1)
def catalog():
    files = collect()

    def read(path):
        return yaml.safe_load(files["ledger/" + path])["data"]

    policy = read("party/eligibility.yaml")
    novice = read("party/guild-novice.yaml")
    if novice["candidateId"] != NOVICE or novice["costP"] != 0 or policy["loanComparison"] != SNAPSHOT_COMPARISON:
        raise ValueError("길드 대여 정책을 확인하세요.")
    guilds = {}
    for path in files:
        if path.startswith("ledger/cities/facilities/") and path.endswith(".yaml"):
            entry = read(path[7:])
            if entry["kind"] == facility_codes.GUILD:
                guilds[path.split("/")[-1][:-5]] = entry["cityId"]
    skills = read("skills/index.yaml")["includes"]["skills"]
    initial = {
        key: novice["startingSkillLevel"] for key, path in skills.items() if read("skills/" + path)["initial"]
    }
    return policy, novice, guilds, initial


def total_cp(data):
    adjustment = 0
    for transition in data.get("seasonTransitions", []):
        adjustment = (
            0 if transition.get("resetPolicy") == achievement_codes.NEW_LIFE else adjustment + transition["adjustment"]
        )
    total = adjustment + sum(
        e["amount"] for e in data.get("cpLedger", []) if e["scope"] in ("GENERAL", "SEASONAL")
    )
    require(type(total) is int and total >= 0, rule_codes.INVALID_STATE, "누적 CP 기록을 확인하세요.")
    return total


def eligible(cp: int, other: object) -> bool:
    """허용 범위의 양 끝을 포함한다. 비교 전에 CP를 반올림하지 않는다."""
    delta = catalog()[0][LOAN_TOLERANCE]
    if type(other) is not int or other < 0:
        return False
    return (BASIS_POINTS - delta) * cp <= BASIS_POINTS * other <= (BASIS_POINTS + delta) * cp


def growth_status(cp, record):
    growth = record["snapshot"].get("partyGrowthSnapshot")
    if not isinstance(growth, dict) or growth.get("version") != 1 or type(growth.get("totalCP")) is not int:
        return game_states.LOAN_MIGRATION_REQUIRED
    return game_states.LOAN_ELIGIBLE if eligible(cp, growth["totalCP"]) else game_states.LOAN_OUT_OF_RANGE


def source_kind(record):
    src = record["source_player_id"]
    guild = record["snapshot"].get("guildSource")
    if src == NOVICE:
        require(
            record["owner_account_id"] is None
            and isinstance(guild, dict)
            and guild.get("candidateId") == src
            and guild.get("guildId"),
            rule_codes.INVALID_STATE,
            "길드 계약 정보를 확인하세요.",
        )
        return game_states.LOAN_GUILD
    require(
        src and ":" not in src and src == record["owner_account_id"] and guild is None,
        rule_codes.INVALID_STATE,
        "대여 소유 정보를 확인하세요.",
    )
    return game_states.LOAN_USER


LOAN_SCOPE = "loanScope"


def loan_scope(data):
    """기존 스토리 계약의 빈 범위와 전용 캐릭터의 월드·시즌을 구분한다."""
    require(story_regions.REGION_REVIEW not in data, rule_codes.INVALID_STATE, "지역 검수 중에는 대여할 수 없습니다.")
    if not data.get(story_regions.OPEN_WORLD):
        return {}
    require(story_regions.is_world_player(data) and data.get(world_channels.WORLD)
            and data.get(world_channels.SEASON), rule_codes.INVALID_STATE, "월드와 시즌을 확인하세요.")
    return world_channels.scope(data)


def selected_loans(db, p):
    ids = p["data"].get("borrowedPartyLoanIds", [])
    require(
        isinstance(ids, list)
        and all(isinstance(i, str) and i for i in ids)
        and len(set(ids)) == len(ids)
        and len(ids) < catalog()[0]["maximumPartyMembers"],
        rule_codes.INVALID_STATE,
        "대여 편성을 확인하세요.",
    )
    if not ids:
        return []
    rows = db.execute(
        """SELECT * FROM game.player_loans WHERE borrower_account_id=%s AND id=ANY(%s) ORDER BY id""",
        (p["id"], ids),
    ).fetchall()
    require(len(rows) == len(ids), rule_codes.INVALID_STATE, "본인 대여 기록을 확인하세요.")
    scope = loan_scope(p["data"])
    lookup = {r["id"]: r for r in rows if r["snapshot"].get(LOAN_SCOPE, {}) == scope}
    return [lookup[i] for i in ids if i in lookup]


def project_formation(db, p, now, fields):
    cp = total_cp(p["data"])
    participants, excluded = [], []
    for loan in selected_loans(db, p):
        member = dict(loanId=loan["id"], name=loan["snapshot"]["name"], sourceKind=source_kind(loan))
        health = loan["health_state"]
        if loan["expires_at"] <= now:
            reason = game_states.LOAN_EXPIRED
        elif not health:
            reason = game_states.LOAN_MIGRATION_REQUIRED
        elif health.get("battleId") is not None:
            reason = game_states.LOAN_IN_BATTLE
        else:
            reason = growth_status(cp, loan)
            if reason == game_states.LOAN_ELIGIBLE:
                health = rested(health, p, min(now, loan["expires_at"]), fields)
            if reason == game_states.LOAN_ELIGIBLE and (
                health.get("healthRecoveryPending") or not read_health_hundredths(health)
            ):
                reason = game_states.LOAN_RECOVERY_PENDING
        if reason == game_states.LOAN_ELIGIBLE:
            participants.append((loan, health, member))
        else:
            excluded.append(dict(member, reason=reason))
    return participants, excluded
