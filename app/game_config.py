"""공개 샘플 월드 실행 설정."""
from pathlib import Path

from app.community_encounter import load_encounter
from app.world_table import load_community_map, load_community_world_table

FORMAT = "community-1"


def load_world():
    root = Path(__file__).resolve().parents[1] / "config"
    world = load_community_world_table(root / "community-world.yaml")
    surface = load_community_map(root / "community-map.yaml")
    return dict(format=FORMAT, channel=world.spawn_channel_address, map=surface,
                encounter=load_encounter(root / "community-encounter.yaml", surface),
                reward=world.fixed_reward_amount)
