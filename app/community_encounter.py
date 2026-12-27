"""샘플 필드의 개인 전투를 월드 상태 버전과 함께 저장한다."""
from app.config_documents import read_managed_yaml_data
from slime_engine.combat import resolve_hit_damage


DEFENSE = "defense"


def load_encounter(path, surface):
    record = read_managed_yaml_data(path)
    fields = {"name", "position", "health", DEFENSE, "playerAttack", "minimumDamage", "guardDivisor"}
    if not isinstance(record, dict) or set(record) != fields:
        raise ValueError("조우 설정 필드를 확인하세요.")
    point = record["position"]
    if (not isinstance(point, dict) or set(point) != {"column", "row"}
            or any(type(n) is not int for n in point.values())
            or not 0 <= point["column"] < surface["columns"] or not 0 <= point["row"] < surface["rows"]
            or point in surface["blocked"]):
        raise ValueError("조우 위치는 통행 가능 셀이어야 합니다.")
    if not isinstance(record["name"], str) or not record["name"].strip():
        raise ValueError("조우 이름이 필요합니다.")
    for key in fields - {"position", "name"}:
        if type(record[key]) is not int or not (0 if key == DEFENSE else 1) <= record[key] <= 2**63-1:
            raise ValueError(f"조우 설정의 {key} 값이 올바르지 않습니다.")
    return record


def read_encounter(database, player_id, record):
    row = database.execute("SELECT remaining FROM community_encounters WHERE player_id=?", (player_id,)).fetchone()
    return {"name": record["name"], "position": record["position"],
            "remaining": row[0] if row else record["health"]}


def attack_encounter(database, player_id, revision, record):
    with database:
        database.execute("BEGIN IMMEDIATE")
        player = database.execute("""SELECT e.revision,p.column_index,p.row_index FROM community_explorers e
                                  JOIN community_positions p USING(player_id) WHERE player_id=?""", (player_id,)).fetchone()
        if player != (revision, record["position"]["column"], record["position"]["row"]):
            raise ValueError("현재 월드 상태를 확인하고 조우 위치로 이동하세요.")
        if database.execute("SELECT 1 FROM community_explorations WHERE player_id=? AND settled=0", (player_id,)).fetchone():
            raise ValueError("탐사가 끝난 뒤 공격하세요.")
        remaining = read_encounter(database, player_id, record)["remaining"]
        if remaining == 0:
            raise ValueError("이미 처치한 몬스터입니다.")
        damage = resolve_hit_damage(record["playerAttack"], record[DEFENSE], False,
                                    minimum_damage=record["minimumDamage"], guard_divisor=record["guardDivisor"])
        database.execute("""INSERT INTO community_encounters VALUES (?,?)
                         ON CONFLICT(player_id) DO UPDATE SET remaining=excluded.remaining""",
                         (player_id, max(0, remaining - damage)))
        database.execute("UPDATE community_explorers SET revision=revision+1 WHERE player_id=?", (player_id,))
