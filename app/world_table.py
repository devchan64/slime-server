"""자체 운영자가 제공한 시작 채널과 고정 보상을 검증한다."""
from dataclasses import dataclass

from app.channel_addresses import normalize_channel_address
from app.config_documents import read_managed_yaml_document


@dataclass(frozen=True)
class CommunityWorldTable:
    spawn_channel_address: str
    fixed_reward_amount: int


def load_community_world_table(world_table_path):
    _, table = read_managed_yaml_document(world_table_path)
    if not isinstance(table, dict) or set(table) != {"spawnChannel", "fixedReward"}:
        raise ValueError("월드 설정에 spawnChannel과 fixedReward가 필요합니다.")
    reward = table["fixedReward"]
    if type(reward) is not int or reward < 0:
        raise ValueError("fixedReward는 음수가 아닌 정수여야 합니다.")
    return CommunityWorldTable(normalize_channel_address(table["spawnChannel"]), reward)


def load_community_map(map_path):
    _, surface = read_managed_yaml_document(map_path)
    if not isinstance(surface, dict) or set(surface) != {"columns", "rows", "start", "blocked"}:
        raise ValueError("맵에는 열·행 수, 시작점, 통행 제한 셀이 필요합니다.")
    if any(type(surface[key]) is not int or surface[key] < 1 for key in ("columns", "rows")):
        raise ValueError("맵 크기는 양의 정수여야 합니다.")
    if not isinstance(surface["blocked"], list):
        raise ValueError("통행 제한 셀은 목록이어야 합니다.")
    for point in [surface["start"], *surface["blocked"]]:
        if (not isinstance(point, dict) or set(point) != {"column", "row"}
                or any(type(value) is not int for value in point.values())
                or not 0 <= point["column"] < surface["columns"]
                or not 0 <= point["row"] < surface["rows"]):
            raise ValueError("맵 좌표가 범위를 벗어났습니다.")
    if surface["start"] in surface["blocked"]:
        raise ValueError("시작점은 통행 가능해야 합니다.")
    return surface
