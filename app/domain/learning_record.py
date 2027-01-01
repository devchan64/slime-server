"""학습 정책과 시범의 내용 지문을 같은 직렬화 규칙으로 계산한다."""
from hashlib import sha256
import json


def fingerprint(record: dict) -> str:
    encoded = json.dumps(record, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return sha256(encoded.encode()).hexdigest()
