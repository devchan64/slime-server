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
