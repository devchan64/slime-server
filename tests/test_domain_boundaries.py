"""DB 없이 서버의 정적 의존 방향을 검사한다. 함수 내부 import도 순환 검사에 포함한다."""

import ast
import sys
from importlib.util import resolve_name
from pathlib import Path
from unittest import TestCase

import slime_engine

SERVER_ROOT = Path(__file__).resolve().parents[1]
ENGINE_PACKAGE = "slime_engine"
REMOVED_PACKAGE = "slime_core"
IMPORT_CALLS = {"import_module", "__import__"}
CONSUMER_DIRS = ("app", "scripts", "tests")
SERVER_PACKAGE = "app"
DOMAIN_PACKAGE = "app.domain"
PACKAGE_ROOTS = {
    ENGINE_PACKAGE: Path(slime_engine.__file__).resolve().parent,
    SERVER_PACKAGE: SERVER_ROOT / SERVER_PACKAGE,
}
DATABASE_DRIVERS = {"psycopg", "sqlite3"}
HTTP_FRAMEWORKS = {"fastapi", "starlette", "uvicorn"}
APPLICATION_PREFIX = "app.application."
REPOSITORY_PREFIX = "app.repositories."


def read_module_sources() -> dict[str, Path]:
    modules = {}
    for root in PACKAGE_ROOTS.values():
        for path in root.rglob("*.py"):
            name = ".".join(path.relative_to(root.parent).with_suffix("").parts)
            modules[name.removesuffix(".__init__")] = path
    return modules


def imported_modules(tree: ast.Module, package: str, *, include_local: bool) -> set[str]:
    """from app import x의 하위 모듈과 상대 경로를 모두 해석한다."""
    imports = set()
    for node in ast.walk(tree) if include_local else tree.body:
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            imports.add(base)
            imports.update(f"{base}.{alias.name}" for alias in node.names)
    return imports


def dependency_graph(*, include_local: bool = True) -> dict[str, set[str]]:
    graph = {}
    for name, path in read_module_sources().items():
        package = name if path.stem == "__init__" else name.rpartition(".")[0]
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        graph[name] = imported_modules(tree, package, include_local=include_local)
    return graph


def cycle_edges(graph: dict[str, set[str]]) -> set[tuple[str, str]]:
    """각 모듈에 돌아오는 경로가 있는 내부 의존만 보고한다."""
    reachable = {}
    for origin in graph:
        pending = [origin]
        visited = set()
        while pending:
            module = pending.pop()
            if module not in visited:
                visited.add(module)
                pending.extend(graph[module] & graph.keys())
        reachable[origin] = visited
    return {
        (source, target)
        for source, imports in graph.items()
        for target in imports & graph.keys()
        if source in reachable[target]
    }


def direct_import_names(node: ast.AST):
    """코드를 실행하지 않고 소스에 직접 적힌 절대 모듈 이름만 읽는다."""
    if isinstance(node, ast.Import):
        yield from (alias.name for alias in node.names)
    elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
        yield node.module
    elif isinstance(node, ast.Call) and node.args:
        name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
        argument = node.args[0]
        if name in IMPORT_CALLS and isinstance(argument, ast.Constant) and isinstance(argument.value, str):
            yield argument.value


class DomainBoundaryTests(TestCase):
    def test_removed_package_stays_out_of_distribution(self):
        self.assertFalse(list((SERVER_ROOT / REMOVED_PACKAGE).rglob("*.py")))
        for filename in ("Dockerfile", ".dockerignore"):
            self.assertNotIn(REMOVED_PACKAGE, (SERVER_ROOT / filename).read_text(encoding="utf-8"))

    def test_consumers_use_owner_modules(self):
        """실행 코드 외에 테스트·도구의 지연 import와 문자열로 지정한 모듈 경로도 검사한다."""
        for directory in CONSUMER_DIRS:
            for path in (SERVER_ROOT / directory).rglob("*.py"):
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                for node in ast.walk(tree):
                    for module in direct_import_names(node):
                        self.assertNotEqual(module.partition(".")[0], REMOVED_PACKAGE, (path, node.lineno))

    def test_relative_and_delayed_imports_are_checked(self):
        tree = ast.parse("from . import rules\ndef run():\n    from .. import api")
        imports = imported_modules(tree, "app.game", include_local=True)
        self.assertIn("app.game.rules", imports)
        self.assertIn("app.api", imports)
        graph = {"app.game.run": imports, "app.api": {"app.game.run"}, "app.game.rules": set()}
        self.assertEqual(cycle_edges(graph), {("app.game.run", "app.api"), ("app.api", "app.game.run")})

    def test_domain_and_adapter_imports(self):
        for name, imports in dependency_graph().items():
            roots = {module.partition(".")[0] for module in imports}
            with self.subTest(module=name):
                root = name.partition(".")[0]
                allowed = (sys.stdlib_module_names - DATABASE_DRIVERS) | {ENGINE_PACKAGE}
                if root == ENGINE_PACKAGE:
                    self.assertFalse(roots - allowed, roots - allowed)
                if name == DOMAIN_PACKAGE or name.startswith(DOMAIN_PACKAGE + "."):
                    for module in imports:
                        if module == DOMAIN_PACKAGE or module.startswith(DOMAIN_PACKAGE + "."):
                            continue
                        self.assertIn(module.partition(".")[0], allowed, module)
                if name.startswith((APPLICATION_PREFIX, REPOSITORY_PREFIX)):
                    self.assertFalse(roots & HTTP_FRAMEWORKS, roots & HTTP_FRAMEWORKS)
                if name.startswith(REPOSITORY_PREFIX):
                    self.assertFalse(any(module.startswith(APPLICATION_PREFIX) for module in imports))

    def test_all_imports_are_acyclic(self):
        self.assertEqual(cycle_edges(dependency_graph()), set())

    def test_worker_and_services_do_not_load_http_adapters(self):
        graph = dependency_graph()
        pending = {"app.postgres_worker"} | {
            name for name in graph if name.startswith((APPLICATION_PREFIX, REPOSITORY_PREFIX))
        }
        visited = set()
        while pending:
            module = pending.pop()
            visited.add(module)
            dependencies = graph[module]
            frameworks = {name.partition(".")[0] for name in dependencies} & HTTP_FRAMEWORKS
            self.assertFalse(frameworks, (module, frameworks))
            pending.update((dependencies & graph.keys()) - visited)

    def test_http_modules_delegate_sql(self):
        """라우트가 부르는 같은 모듈의 보조 함수도 SQL을 직접 실행하지 않는다."""
        for name, path in read_module_sources().items():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            package = name if path.stem == "__init__" else name.rpartition(".")[0]
            imports = imported_modules(tree, package, include_local=True)
            if not any(module.partition(".")[0] in HTTP_FRAMEWORKS for module in imports):
                continue
            calls = [
                node.lineno
                for node in ast.walk(tree)
                if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"execute", "executemany"}
            ]
            self.assertFalse(calls, (name, calls))
