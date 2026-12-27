"""스토리 DSL과 재생 API의 문자열 계약. 장면 명령과 재생 입력은 별도로 변경된다."""

OPENING_SCENE = "opening"

# 장면 명령
SAY = "say"
CHOICE = "choice"
BRANCH = "branch"
ARRIVE = "arrive"
TRANSFER = "transfer"
INSPECT = "inspect"
INTERACT = "interact"
HANDOFF = "handoff"
MOVE_ACTOR = "moveActor"
JOIN = "join"
LEAVE = "leave"
BATTLE = "battle"
RECORD = "record"
REWARD = "reward"
COMPLETE = "complete"
PARALLEL = "parallel"
SHOW = "show"
CAMERA = "camera"
APPEAR = "appear"
DISAPPEAR = "disappear"
FACE = "face"
EMOTE = "emote"
MOTION = "motion"
MOVE_VISUAL = "moveVisual"
SOUND = "sound"
MUSIC = "music"
FADE = "fade"
WAIT = "wait"

# 조건 연산자
CONDITION_EQ = "eq"
CONDITION_NE = "ne"
CONDITION_ALL = "all"
CONDITION_ANY = "any"
CONDITION_NOT = "not"

# 재생 입력
EVENT_PAUSE = "pause"
EVENT_RESUME = "resume"
EVENT_SKIP = "skip"
EVENT_CHILD = "child"
EVENT_CHOICE = "choice"
EVENT_BATTLE = "battle"
EVENT_CONTINUE = "continue"
EVENT_SHOWN = "shown"
EVENT_APPROVED = "approved"

# 화면 상태
COMPLETED = "COMPLETED"
PAUSED = "PAUSED"
WAIT_INPUT = "WAIT_INPUT"
WAIT_ANIMATION = "WAIT_ANIMATION"
WAIT_CHOICE = "WAIT_CHOICE"
WAIT_BATTLE = "WAIT_BATTLE"
WAIT_EVENT = "WAIT_EVENT"

# 클라이언트 동작
ACTION_ARRIVE = "ARRIVE"
ACTION_CONTINUE = "CONTINUE"
ACTION_SHOWN = "SHOWN"

# 전투 결과 간선
OUTCOME_VICTORY = "victory"
OUTCOME_DEFEAT = "defeat"
OUTCOME_ESCAPE = "escape"
BATTLE_OUTCOMES = (OUTCOME_VICTORY, OUTCOME_DEFEAT, OUTCOME_ESCAPE)
