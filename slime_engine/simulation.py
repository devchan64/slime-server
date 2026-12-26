"""저장된 시드와 추첨 순번으로 같은 실행을 재현한다. 저장 상태는 변경하지 않는다."""

from hashlib import sha256
from random import Random


def damage_roll(seed: str, counter: int, maximum: int) -> int:
    return Random(f"{seed}:{counter}").randint(1, maximum)


def movement_roll(seed: str, counter: int, scale: int) -> tuple[int, int]:
    """균일 분포를 위해 남는 구간을 건너뛴다. 버린 추첨도 다음 순번에 반영한다."""
    if not 0 < scale <= 1 << 256:
        raise ValueError("이동 추첨 범위를 확인하세요.")
    limit = (1 << 256) - (1 << 256) % scale
    while True:
        value = int.from_bytes(sha256(f"{seed}:{counter}".encode()).digest(), "big")
        counter += 1
        if value < limit:
            return value % scale, counter
