"""선택한 장면 ID를 저장하는 대본의 진행과 여정 미리보기."""
from collections.abc import Collection, Mapping

OPTIONS = "options"
ROUTES = "routes"
NEXT = "next"


def successor(scene: Mapping, choices: Collection[str]) -> str | None:
    """선택 기록이 없는 갈림길에서는 실제 진행을 결정하지 않는다."""
    if OPTIONS in scene:
        return next((target for target in scene[OPTIONS] if target in choices), None)
    if ROUTES in scene:
        return next((target for origin, target in scene[ROUTES].items() if origin in choices), None)
    return scene.get(NEXT)


def preview(scenes: Mapping[str, Mapping], start: str, choices: Collection[str]) -> tuple[str, ...]:
    """미선택 구간은 첫 선택지로 예상한다. 저장 기록은 바꾸지 않고 순환 시 중단한다."""
    path = []
    visited = set()
    key = start
    while key in scenes and key not in visited:
        path.append(key)
        visited.add(key)
        scene = scenes[key]
        if OPTIONS in scene:
            key = successor(scene, choices) or next(iter(scene[OPTIONS]), None)
        else:
            key = successor(scene, visited)
    return tuple(path)
