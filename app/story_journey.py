"""가람편 최초 완료 지원. 캐릭터 상태와 함께 이야기 명령 트랜잭션에서 저장한다."""
from app import story_codes as codes
from dataclasses import asdict, dataclass

from app.domain import field_points
from app.domain.health_precision import HEALTH_POINT_FRACTION_SCALE, change_health_hundredths
from app.domain.player_precision import read_attribute_hundredths
from app.domain.vitality import maximum_health
from app.postgres_game_progression import grant_cp

COMPLETE = codes.COMPLETE
HISTORY = "garamJourneyRewards"
PREVIEW = "completionReward"
REVIEW = "developerStoryCheckpoint"
SEASONAL = "SEASONAL"
SOURCE = "garam_scene"
BODY = "body"
CP_LEDGER = "cpLedger"
SP_LEDGER = "spLedger"


@dataclass(frozen=True)
class Reward:
    fp: int = 0
    cp: int = 0
    sp: int = 0
    heal: int = 0


# 장거리 이동 지원은 출발 장면을 여는 직전 명령에서 지급한다.
REWARDS = {
    "CS-GARAM-SC0016": Reward(fp=100),
    "CS-GARAM-SC0017": Reward(cp=2, sp=1),
    "CS-GARAM-SC0020": Reward(cp=3, sp=1),
    "CS-GARAM-SC0022": Reward(cp=3, sp=1),
    "CS-GARAM-SC0025": Reward(fp=240, cp=2, sp=1),
    "CS-GARAM-SC0027": Reward(cp=2),
    "CS-GARAM-SC0029": Reward(cp=3, sp=1, heal=50),
}


def pending(data, scene):
    """완료 이력이 있는 구 저장본과 검수 재생에는 소급 지급하지 않는다."""
    if REVIEW in data or scene in data.get(HISTORY, {}):
        return None
    if scene in data.get("garamPlayback", {}).get("completedScenes", ()):
        return None
    reward = REWARDS.get(scene)
    return asdict(reward) if reward else None


def grant_completion(data, scene, now):
    """현재 장면의 완료가 승인된 뒤, completedScenes를 갱신하기 전에만 호출한다."""
    reward = pending(data, scene)
    if not reward:
        return
    season = data["achievementSeasonId"]
    source = f"{SOURCE}:{scene}"
    receipt = dict(id=f"season:{season}:{source}", achievementId=source, revision=1,
                   scope=SEASONAL, seasonId=season, sourceType=SOURCE, sourceId=scene, createdAt=now)
    if reward["fp"]:
        field_points.recover(data, now)
        before = data["fp"]
        field_points.credit_points(data, reward["fp"], now)
        reward["fp"] = data["fp"] - before
    if reward["cp"]:
        grant_cp(data, reward["cp"], SEASONAL)
        data[CP_LEDGER].append(dict(receipt, amount=reward["cp"], balanceAfter=data["cp"],
                                    generalBalanceAfter=data["cpGeneral"], seasonalBalanceAfter=data["cpSeasonal"]))
    if reward["sp"]:
        data["sp"] += reward["sp"]
        data[SP_LEDGER].append(dict(receipt, amount=reward["sp"], balanceAfter=data["sp"]))
    if reward["heal"]:
        maximum = maximum_health(read_attribute_hundredths(data, BODY))
        change_health_hundredths(data, maximum * HEALTH_POINT_FRACTION_SCALE * reward["heal"] // 100, maximum)
    data.setdefault(HISTORY, {})[scene] = dict(reward, createdAt=now)


# 기존 공개 실행본에는 편집 서비스의 등록본 변경이 아직 포함되지 않았다.
# 등록 당시 구 수치와 일치할 때만 보완해 이후 발행본의 새 수치를 덮지 않는다.
ENCOUNTER_UPDATES = {
    "story-relay-rear": (129, (95, 14, 8), 119, (80, 12, 7)),
    "story-record-yard": (143, (74, 14, 9), 130, (70, 13, 8)),
    "story-return-pursuit": (153, (120, 18, 10), 140, (110, 16, 8)),
}


def encounter_for_step(bindings, step):
    """전투 준비 안내와 실제 전투에 같은 수치를 사용하고 원본과 다른 적은 그대로 둔다."""
    key = step["encounter"]
    encounter = bindings["encounters"][key]
    if key not in ENCOUNTER_UPDATES:
        return encounter
    previous_power, previous_stats, power, stats = ENCOUNTER_UPDATES[key]
    first, *others = encounter["opponents"]
    combat = first["combatStats"]
    if encounter["recommendedPower"] != previous_power or (combat["hp"], combat["attack"], combat["defense"]) != previous_stats:
        return encounter
    hp, attack, defense = stats
    updated = dict(first, combatStats=dict(combat, hp=hp, attack=attack, defense=defense))
    return dict(encounter, recommendedPower=power, opponents=[updated, *others])
