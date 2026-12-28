"""가람 인계터 시범 보상. 잠긴 플레이어의 이동 명령 트랜잭션 안에서만 처리한다."""
from app import story_codes, story_journey, rule_codes
from app.domain import story_regions
from app.domain.rewards import COINS
from app.rule_errors import require

SCENE = "CS-GARAM-SC0018"
STORY = "CS-GARAM"
STEP = "step-01"
FOLLOWING_STEP = "step-02"
PROGRESS = "storyPrologue"
OBJECTIVE = "갈대나루 인계터에 도착한다"
BEAT = 0
VERSION = 1
BUDGET = "adventurer-guild-story"
RETRY = "RETRY_STORY_REWARDS"
PENDING = "PENDING"
PAID = "PAID"
PLAYBACK = "garamPlayback"
COMPLETED = "completedScenes"
KEY = (STORY, SCENE, BEAT)
REFERENCE = "rewardRef"
REWARDS = "rewards"
MONEY = "moneyP"
STATUS = "status"
AMOUNT = "amount_p"
BALANCE = "balance_p"
ID = "id"
DATA = "data"
STEP_ID = "stepId"
SCENE_ID = "sceneId"
OP = "op"
BUDGET_ID = "budget_id"
ROW = """SELECT amount_p,status,budget_id FROM game.story_reward_payments
         WHERE player_id=%s AND story_id=%s AND scene_id=%s AND beat_index=%s"""


def active_amount(data, scene, step, bindings):
    """검수와 과거 완료자를 제외한다. 새 목표를 단순히 좌표로 추정하지 않는다."""
    if story_journey.REVIEW in data or SCENE in data.get(PLAYBACK, {}).get(COMPLETED, ()):
        return None
    if scene != SCENE or step[ID] != STEP or step[OP] != story_codes.ARRIVE:
        return None
    ref = step.get(REFERENCE)
    if not ref:
        return None
    amount = bindings[REWARDS][ref][MONEY]
    require(type(amount) is int and amount > 0, rule_codes.INVALID_STATE, "도착 보상 금액을 확인하세요.")
    return amount


def project(db, player, me):
    """저장된 원장을 기준으로 도착 직후 영수증과 재접속 시 미지급 목록을 표시한다."""
    data = player[DATA]
    progress = me.get(PROGRESS) or {}
    if story_journey.REVIEW in data or not progress or story_regions.current_story(data) != story_regions.GARAM:
        return
    row = db.execute(ROW, (player[ID], *KEY)).fetchone()
    if not row:
        return
    waiting = row[STATUS] == PENDING
    if waiting:
        me.update(storyPendingRewards=[dict(storyId=STORY, sceneId=SCENE, beatIndex=BEAT, moneyP=row[AMOUNT])])
    if progress.get(SCENE_ID) != SCENE:
        return
    if progress.get(STEP_ID) == FOLLOWING_STEP:
        progress.update(lastArrivalReward=dict(sceneId=SCENE, objectiveLabel=OBJECTIVE,
                                               moneyP=row[AMOUNT], status=row[STATUS]))
    if progress.get(STEP_ID) == STEP:
        preview = dict(moneyP=row[AMOUNT], alreadyClaimed=not waiting)
        if waiting:
            preview[STATUS] = PENDING
        progress.update(arrivalReward=preview)


def verified_balance(db):
    """모든 차감 경로가 예산을 먼저 잠근다. 검증 불가능한 배정은 지급에 쓰지 않는다."""
    balance = db.execute("""SELECT balance_p FROM game.story_reward_budgets
        WHERE budget_id=%s FOR UPDATE""", (BUDGET,)).fetchone()
    require(balance is not None, rule_codes.INVALID_STATE, "스토리 의뢰 예산이 없습니다.")
    records = db.execute("""SELECT coalesce(sum(a.amount_p),0) AS allocated,
        count(*) FILTER (WHERE i.issuance_id IS NULL OR p.approval_id IS NULL OR
        i.approval_id <> a.approval_id OR i.amount_p <> a.amount_p OR p.amount_p <> i.amount_p OR
        p.approved_at > i.issued_at OR i.issued_at > a.allocated_at OR p.revoked_at <= i.issued_at) AS invalid
        FROM game.story_reward_allocations a
        LEFT JOIN game.story_reward_issuances i ON i.issuance_id=a.source_reference
        LEFT JOIN game.story_reward_issuance_approvals p ON p.approval_id=a.approval_id
        WHERE a.budget_id=%s""", (BUDGET,)).fetchone()
    paid = db.execute("""SELECT coalesce(sum(amount_p),0) AS spent FROM game.story_reward_payments
        WHERE budget_id=%s AND status=%s""", (BUDGET, PAID)).fetchone()
    require(not records["invalid"] and records["allocated"] - paid["spent"] == balance[BALANCE],
            rule_codes.INVALID_STATE, "스토리 의뢰 예산과 지급 합계가 다릅니다.")
    return balance[BALANCE]


def settle(db, player, now, amount=None):
    """최초 도착만 대기 건을 만들며 재시도는 기존 금액을 사용한다. 실패는 호출자가 롤백한다."""
    require(story_journey.REVIEW not in player[DATA], rule_codes.INVALID_ACTION, "검수 중에는 지급하지 않습니다.")
    identity = (player[ID], *KEY)
    balance = verified_balance(db)
    if amount is not None:
        db.execute("""INSERT INTO game.story_reward_payments
            (player_id,story_id,scene_id,beat_index,content_version,budget_id,amount_p,status,created_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                   (*identity, VERSION, BUDGET, amount, PENDING, now))
    row = db.execute(ROW + " FOR UPDATE", identity).fetchone()
    require(row is not None and row[BUDGET_ID] == BUDGET, rule_codes.INVALID_ACTION, "도착 보상 기록을 확인하세요.")
    if row[STATUS] == PAID or balance < row[AMOUNT]:
        return
    db.execute("UPDATE game.story_reward_budgets SET balance_p=balance_p-%s WHERE budget_id=%s",
               (row[AMOUNT], BUDGET))
    db.execute("""UPDATE game.story_reward_payments SET status=%s,paid_at=%s
        WHERE player_id=%s AND story_id=%s AND scene_id=%s AND beat_index=%s""", (PAID, now, *identity))
    player[DATA][COINS] += row[AMOUNT]
