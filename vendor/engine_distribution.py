"""엔진이 설치되기 전에도 실행할 수 있는 소비 저장소용 배포본 검사기."""

import argparse
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
from zipfile import BadZipFile, ZipFile

ENGINE_MODULE = "slime_engine"
ENGINE_VERIFIER = f"{ENGINE_MODULE}.verify_install"
ENGINE_VENDOR = "vendor"
CHECKSUM_FILE = "SHA256SUMS"
REQUIREMENTS = "requirements.txt"
WHEEL_SUFFIX = "-py3-none-any.whl"
WHEEL_PATTERN = f"{ENGINE_MODULE}-*.whl"
PIN_PREFIX = f"./{ENGINE_VENDOR}/{ENGINE_MODULE}-"
SOURCE_SUFFIX = ".py"
DIST_INFO_SUFFIX = ".dist-info"
SITE_PATTERN = "lib/python*/site-packages"
VENV_CONFIG = "pyvenv.cfg"
REPAIR_OPTION = "--repair"
REQUIREMENTS_ARGUMENT = "requirements"


class EngineSourceMismatch(ValueError):
    """같은 버전의 설치 기록이 있으나 배포본에 포함된 소스가 없거나 다르다."""


def verified_engine_wheel(repository: Path) -> Path:
    """체크섬 목록에 적힌 경로를 열지 않고 실제 배포 파일의 이름과 내용을 대조한다."""
    vendor = repository / ENGINE_VENDOR
    wheels = list(vendor.glob(WHEEL_PATTERN))
    if len(wheels) != 1 or not wheels[0].name.endswith(WHEEL_SUFFIX):
        raise ValueError("엔진 Wheel 한 개가 필요합니다.")
    wheel = wheels[0]
    recorded = (vendor / CHECKSUM_FILE).read_text(encoding="ascii").split()
    if recorded != [sha256(wheel.read_bytes()).hexdigest(), wheel.name]:
        raise ValueError("엔진 Wheel의 파일명 또는 체크섬이 일치하지 않습니다.")
    return wheel


def pinned_engine_wheel(repository: Path, requirements: Path = Path(REQUIREMENTS)) -> Path:
    """설치 목록의 엔진 경로는 소비 저장소 루트 기준으로 한 번만 지정한다."""
    wheel = verified_engine_wheel(repository)
    lines = (repository / requirements).read_text(encoding="utf-8").splitlines()
    pins = [line.strip() for line in lines if line.strip().startswith(PIN_PREFIX)]
    if pins != [f"./{wheel.relative_to(repository).as_posix()}"]:
        raise ValueError(f"{requirements}의 엔진 경로가 배포본과 일치하지 않습니다.")
    return wheel


def local_engine_package(environment: Path, wheel: Path) -> Path | None:
    """같은 버전의 설치 기록이 하나일 때만 해당 가상환경의 패키지 위치를 반환한다."""
    metadata = wheel.name.removesuffix(WHEEL_SUFFIX) + DIST_INFO_SUFFIX
    records = list(environment.glob(f"{SITE_PATTERN}/{metadata}"))
    if not records:
        return None
    if len(records) != 1:
        raise ValueError("엔진 설치 정보가 중복되었습니다.")
    package = records[0].parent / ENGINE_MODULE
    if any(not path.resolve().is_relative_to(environment.resolve()) for path in (records[0], package)):
        raise ValueError("가상환경 외부의 엔진 설치 경로는 변경하지 않습니다.")
    return package


def check_engine_sources(package: Path, wheel: Path) -> None:
    """추가 파일은 자동으로 제거하지 않는다. 누락과 내용 불일치만 복구 대상으로 구분한다."""
    prefix = ENGINE_MODULE + "/"
    with ZipFile(wheel) as archive:
        expected = {name for name in archive.namelist() if name.startswith(prefix) and name.endswith(SOURCE_SUFFIX)}
        actual = {prefix + path.relative_to(package).as_posix(): path for path in package.rglob("*" + SOURCE_SUFFIX)}
        if not expected or actual.keys() - expected:
            raise ValueError("엔진 설치 파일 목록이 배포본과 다릅니다.")
        if expected - actual.keys():
            raise EngineSourceMismatch("엔진 설치 파일이 누락되었습니다.")
        for name, path in actual.items():
            if path.read_bytes() != archive.read(name):
                raise EngineSourceMismatch(f"배포본과 다른 엔진 파일입니다. {name}")


def repair_engine_sources(python: Path, wheel: Path, run) -> None:
    """일반 설치 후 같은 버전의 소스 손상만 한 번 복구한다. 설치 및 재검증 실패는 전달한다."""
    environment = python.parent.parent
    package = local_engine_package(environment, wheel)
    if package is None:
        raise ValueError("현재 엔진 버전의 설치 정보가 없습니다.")
    try:
        check_engine_sources(package, wheel)
    except EngineSourceMismatch:
        if not (environment / VENV_CONFIG).is_file():
            raise ValueError("가상환경에서만 엔진을 복구할 수 있습니다.") from None
        run([str(python), "-I", "-m", "pip", "install", "--no-index", "--no-deps", "--force-reinstall", str(wheel)])
        check_engine_sources(package, wheel)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(REQUIREMENTS_ARGUMENT, type=Path)
    parser.add_argument(REPAIR_OPTION, action="store_true")
    args = parser.parse_args()
    try:
        wheel = pinned_engine_wheel(Path.cwd(), args.requirements)
        if args.repair:
            repair_engine_sources(Path(sys.executable), wheel, subprocess.check_call)
    except (OSError, ValueError, BadZipFile, subprocess.CalledProcessError) as error:
        parser.exit(1, f"엔진 배포본 확인 실패 — {error}\n")


if __name__ == "__main__":
    main()
