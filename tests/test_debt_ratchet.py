"""Freeze existing size exceptions and reject new duplicate function bodies."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILE_CAPS = {
    'acp_lifecycle.py': 656,
    'acp_scope.py': 586,
    'teammates_service.py': 1496,
}
FUNCTION_CAPS = {
    'acp_lifecycle.py:AcpLifecycle._exchange': 115,
    'teammates_config.py:parse': 174,
    'teammates_consent.py:_proposal': 118,
    'teammates_service.py:TeammatesService.chain': 107,
    'teammates_service.py:TeammatesService._assign': 156,
    'teammates_service.py:TeammatesService.roster': 147,
}
KNOWN_DUPLICATES = set()


def _sources(directory):
    for path in sorted(directory.iterdir()):
        if path.is_dir():
            if path.name in {'tests', 'bench', '.git', '.venv'} or path.name.startswith('.pytest'):
                continue
            if not path.is_symlink():
                yield from _sources(path)
        elif path.suffix == '.py':
            yield path.relative_to(ROOT).as_posix(), path.read_text(encoding='utf-8')


def _functions(module):
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef)
    for node in module.body:
        if isinstance(node, kinds):
            yield node.name, node
        elif isinstance(node, ast.ClassDef):
            for method in node.body:
                if isinstance(method, kinds):
                    yield f'{node.name}.{method.name}', method


def _inventory(sources):
    files, functions, bodies = {}, {}, {}
    for path, text in sources:
        files[path] = len(text.splitlines())
        for name, node in _functions(ast.parse(text, filename=path)):
            identity = f'{path}:{name}'
            functions[identity] = node.end_lineno - node.lineno + 1
            body = node.body[1:] if ast.get_docstring(node) is not None else node.body
            if sum(1 for stmt in body for _ in ast.walk(stmt)) >= 25:
                key = tuple(ast.dump(stmt, include_attributes=False) for stmt in body)
                bodies.setdefault(key, []).append(identity)
    return files, functions, bodies


FILES, FUNCTIONS, BODIES = _inventory(_sources(ROOT))


def _assert_loc(counts, caps, default):
    errors = []
    for identity in sorted(counts.keys() | caps.keys()):
        limit = caps.get(identity, default)
        count = counts.get(identity)
        if count is None:
            errors.append(f'{identity}: missing, remove cap {limit}')
        elif count > limit:
            errors.append(f'{identity}: {count} LOC exceeds limit {limit}')
        elif identity in caps and limit - count >= 26:
            errors.append(f'{identity}: {count} LOC, reduce or remove cap {limit}')
    assert not errors, '\n'.join(errors)


def test_file_loc():
    _assert_loc(FILES, FILE_CAPS, 500)


def test_function_loc():
    _assert_loc(FUNCTIONS, FUNCTION_CAPS, 90)


def test_duplicate_bodies():
    pairs = set()
    for group in BODIES.values():
        names = sorted(group)
        for i, first in enumerate(names):
            pairs.update((first, second) for second in names[i + 1:])
    assert pairs == KNOWN_DUPLICATES
