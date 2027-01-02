"""공개 게임 원장을 관리 ID로 읽고 문서 간 참조를 검증한다."""
from pathlib import Path

from app.config_documents import read_managed_yaml_document
from app.domain.action_points import ACTION_POINTS_DOCUMENT, validate_action_point_rules
from app.domain.battle_skills import ACTIONS, SKILL_ACTIONS_DOCUMENT, validate_battle_skills
from app.domain.knowledge import KNOWLEDGE_DOCUMENT, KnowledgeCatalog
from app.domain.skill_growth import INDEX_DOCUMENT, validate_growth_rules

DOCUMENT_VALIDATORS = {
    KNOWLEDGE_DOCUMENT: KnowledgeCatalog,
    INDEX_DOCUMENT: validate_growth_rules,
    ACTION_POINTS_DOCUMENT: validate_action_point_rules,
    SKILL_ACTIONS_DOCUMENT: validate_battle_skills,
}

DEFAULT_LEDGER = Path(__file__).resolve().parents[1] / "ledger"


def load_game_ledger(root=DEFAULT_LEDGER):
    root = Path(root)
    documents = {}
    paths = set()
    references = []
    for path in sorted(root.rglob("*.yaml")):
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"원장 경로 이탈 {path}")
        identifier, data = read_managed_yaml_document(path)
        if identifier in documents:
            raise ValueError(f"중복 관리 ID {identifier}")
        validate = DOCUMENT_VALIDATORS.get(identifier)
        if validate is not None:
            try:
                validate(data)
            except ValueError as error:
                raise ValueError(f"{path} 원장 오류. {error}") from error
        documents[identifier] = data
        paths.add(path)
        if isinstance(data, dict) and "includes" in data:
            groups = data["includes"]
            if not isinstance(groups, dict):
                raise ValueError(f"잘못된 includes {path}")
            for group in groups.values():
                if not isinstance(group, dict):
                    raise ValueError(f"잘못된 참조 목록 {path}")
                for ref in group.values():
                    if not isinstance(ref, str) or Path(ref).is_absolute() or ".." in Path(ref).parts:
                        raise ValueError(f"잘못된 참조 경로 {path}")
                    references.append((path, ref))
    if not documents:
        raise ValueError(f"빈 원장 {root}")
    for source, ref in references:
        if source.parent / ref not in paths:
            raise ValueError(f"참조 문서 누락 {source} → {ref}")
    if KNOWLEDGE_DOCUMENT in documents:
        from app.domain.swordplay import current_actions
        from app.domain.learning_policy import compile_policy

        if SKILL_ACTIONS_DOCUMENT not in documents:
            raise ValueError("지식 전수에 필요한 액션 정의가 없습니다.")
        compile_policy(documents[KNOWLEDGE_DOCUMENT], current_actions(documents[SKILL_ACTIONS_DOCUMENT][ACTIONS]))
    return documents


if __name__ == "__main__":
    print(f"게임 원장 {len(load_game_ledger())}개 검증 완료")
