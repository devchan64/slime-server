"""서버에 포함된 엔진의 소스와 라이선스를 실행 전에 검사한다."""

import ast
import json
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "slime_engine"
LOCK = "slime-engine.lock.json"
LICENSE = "LICENSE"
INITIALIZER = "__init__.py"
VERSION = "__version__"
FILES = "files"
RELEASE = "version"


def source_version(package: Path) -> str:
    """검증 대상 코드를 실행하지 않고 버전 상수만 읽는다."""
    tree = ast.parse((package / INITIALIZER).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == VERSION for target in node.targets
        ):
            return ast.literal_eval(node.value)
    raise ValueError("Python 엔진에 버전이 없습니다.")


def verify(root: Path) -> None:
    package = root / PACKAGE
    manifest = json.loads((root / LOCK).read_text(encoding="utf-8"))
    expected = manifest[FILES]
    sources = {path.relative_to(package).as_posix() for path in package.rglob("*.py")}
    sources.add(LICENSE)
    if sources != expected.keys():
        raise ValueError(f"엔진 파일 목록 불일치 {sorted(sources ^ expected.keys())}")
    for name, digest in expected.items():
        if sha256((package / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"엔진 파일 내용 불일치 {name}")
    if source_version(package) != manifest[RELEASE]:
        raise ValueError("엔진 버전 불일치")


if __name__ == "__main__":
    verify(ROOT)
