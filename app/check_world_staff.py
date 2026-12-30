"""오픈월드 시작 장비의 배포 입력 또는 지급 정의 후보를 읽기 전용으로 점검한다."""
import argparse
from pathlib import Path

from app.application.world_equipment import STAFF, checked_staff
from app.config_documents import read_unique_yaml_document
from app.item_catalog import WORLD_STARTER, catalog

CANDIDATE_FLAG = "--candidate"


def check_registration(rules, candidate=None):
    """후보 파일은 지급 장비 ID로 시작한다. 공유 카탈로그와 발행 원장은 변경하지 않는다."""
    if candidate is not None:
        proposed = read_unique_yaml_document(candidate)
        if not isinstance(proposed, dict) or set(proposed) != {STAFF}:
            raise ValueError(f"후보 파일에는 {STAFF} 한 항목만 지정하세요.")
        rules = {**rules, WORLD_STARTER: proposed}
    return checked_staff(rules)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(CANDIDATE_FLAG, type=Path, help="지급 장비 ID로 시작하는 YAML 후보 파일")
    args = parser.parse_args()
    try:
        check_registration(catalog(), args.candidate)
    except ValueError as error:
        parser.exit(1, f"{STAFF} 등록 검사 실패 · {error}\n")
    print("후보 검사 통과 · 원장 미반영" if args.candidate else "배포 입력의 지급 장비 검사 통과")


if __name__ == "__main__":
    main()
