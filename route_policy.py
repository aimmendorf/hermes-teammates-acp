"""Read-only assignment planning. No card lookups, ledger writes or runner calls."""
import hashlib
import os
import re
import stat
from pathlib import Path

from .quota_snapshot import quota_for, read_snapshot
from .teammates_config import (NATIVE_ROUTES, bifrost_kind, blocking_errors, codex_writer_role,
                               parse, staged_tool_writer_role)
from .teammates_service import error, role_hash

_PREVIEW_KEYS = {'preview', 'teammate', 'goal', 'board', 'kanban_task', 'writable_paths', 'source_root', 'read_paths',
                 'fork_from_run_id'}


def _reserved(part):
    # Reject Windows device aliases on every platform, including extensions.
    stem = part.split('.', 1)[0].rstrip().upper()
    return stem in {'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$'} or bool(
        re.fullmatch(r'(COM|LPT)[0-9¹²³]', stem))


def check_node(node):
    info = node.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError('links and reparse points are not allowed')
    return info


def checked_root(root):
    base = Path(root)
    if not base.is_absolute() or root.replace('\\', '/').startswith('//') or '..' in base.parts:
        raise ValueError('preview_root must be an absolute local directory')

    for folder in (*reversed(base.parents), base):
        if not stat.S_ISDIR(check_node(folder).st_mode):
            raise ValueError('invalid preview_root')
    return base.resolve(strict=True)


def project_root(value):
    """Validate local Git structure without executing project hooks or reading its config."""
    from hermes_constants import get_default_hermes_root, get_hermes_home
    if not isinstance(value, str) or not value.isprintable():
        raise ValueError('An absolute repository source_root is required.')
    root = checked_root(value)
    if root == Path(root.anchor):
        raise ValueError('Drive roots are not repositories.')
    def outside_profile(path):
        for home in (get_hermes_home(), get_default_hermes_root()):
            home = Path(home).resolve()
            if path.is_relative_to(home) or home.is_relative_to(path):
                raise ValueError('Source must not overlap Hermes data.')
    outside_profile(root)
    git = root / '.git'
    def directory(path):
        # Common dirs for linked worktrees normally contain ../.. . Resolve each
        # component before accepting it, without walking through reparse points.
        node = Path(path.anchor)
        for part in path.parts[1:]:
            node = node.parent if part == '..' else node / part
            if not stat.S_ISDIR(check_node(node).st_mode):
                raise ValueError('Invalid Git metadata directory.')
        outside_profile(node.resolve(strict=True))
        return node
    def pointer(path, prefix=''):
        text = read_input(path)[0].decode('utf-8').strip()
        if not text.startswith(prefix) or not text[len(prefix):].strip():
            raise ValueError('Invalid Git pointer.')
        target = text[len(prefix):].strip()
        if target.startswith(('\\', '/')) and os.name == 'nt':
            raise ValueError('Remote Git paths not allowed.')
        return directory(path.parent / target)
    if stat.S_ISREG(check_node(git).st_mode):
        git = pointer(git, 'gitdir: ')
    head = read_input(git / 'HEAD')[0].decode('utf-8').strip()
    if not re.fullmatch(r'ref: refs/[^\s]+|[a-fA-F0-9]{40}(?:[a-fA-F0-9]{24})?', head):
        raise ValueError('Invalid Git HEAD.')
    common = pointer(git / 'commondir') if (git / 'commondir').exists() else git
    for name in ('refs', 'objects'):
        if not stat.S_ISDIR(check_node(common / name).st_mode):
            raise ValueError('Invalid Git repository.')
    return str(root)


def _scope(access, paths, root, *, reading=False, creatable=()):
    """Validate every component, including the missing tail of a proposed file."""
    if not isinstance(paths, list) or len(paths) > 64:
        raise ValueError('Expected an array of at most 64 file names.')
    if reading and (access not in ('read_only', 'scoped_write') or not paths):
        raise ValueError('Expected explicit read paths for a private role.')
    if access != 'scoped_write' and not reading:
        if paths:
            raise ValueError('Only scoped_write permits writable_paths.')
        return [], None
    if not paths or not isinstance(root, str) or not root:
        raise ValueError('Provide explicit file names and a repository source_root.')
    base = checked_root(root)
    normalized, seen = [], set()
    for path in paths:
        if not isinstance(path, str) or not path or len(path) > 512 or not path.isprintable():
            raise ValueError('Expected a relative file name.')
        parts = path.replace('\\', '/').split('/')
        node = base
        missing = False
        for pos, part in enumerate(parts):
            if (not part or part.endswith((' ', '.')) or any(c in part for c in ':*?<>"|[]')
                    or part.casefold() == '.git' or _reserved(part)):
                raise ValueError('Expected a literal relative path without aliases or traversal.')
            node /= part
            if missing:
                continue
            try:
                info = check_node(node)
            except FileNotFoundError:
                if access != 'scoped_write' or path not in creatable:
                    raise
                missing = True
                continue
            actual = node.resolve(strict=True).relative_to(base)
            if actual.as_posix().casefold() != '/'.join(parts[:pos+1]).casefold():
                raise ValueError('Path alias not permitted.')
            node = base / actual
            if pos < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
                raise ValueError('Expected a directory.')
        key = '/'.join(parts).casefold()
        if not missing and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise ValueError('Expected a single-link regular file.')
        if any(key == k or key.startswith(k + '/') or k.startswith(key + '/') for k in seen):
            raise ValueError('Duplicate or conflicting input paths.')
        seen.add(key)
        normalized.append(node.relative_to(base).as_posix())
    return normalized, str(base)


def preview_assignment(service, args, *, config=None):
    if args.keys() - _PREVIEW_KEYS:
        return error('invalid_preview', 'Preview requires a self-contained goal, not history or overrides.')
    goal = args.get('goal')
    if not isinstance(goal, str) or not goal.strip() or len(goal) > 12000:
        return error('invalid_preview', 'Provide an explicit goal of up to 12000 characters.')
    for key, limit in (('board', 64), ('kanban_task', 200)):
        if key in args and (not isinstance(args[key], str) or not args[key].strip() or len(args[key]) > limit):
            return error('invalid_preview', f'Invalid {key}.')
    if 'board' in args and 'kanban_task' not in args:
        return error('invalid_preview', 'board requires kanban_task')
    if config is None:
        config = parse(service.config_reader())
    name = args.get('teammate')
    problems = blocking_errors(config, name if isinstance(name, str) else None)
    if ('fork_from_run_id' in args and not config['global_config_errors']
            and isinstance(name, str) and name in config['teammates']):
        from .acp_sessions import blind_role
        role = config['teammates'][name]
        source = args['fork_from_run_id']
        if (blind_role(name) or role.get('route') != 'agy-acp'
                or role.get('access') not in ('read_only', 'scoped_write') or role.get('web_research')
                or not isinstance(source, str) or not source.strip() or len(source) > 128 or not args.get('source_root')):
            return error('invalid_fork', 'Forks require a private AGY project role; tester and reviewer must be blind.')
    if problems:
        return error('config_error', '; '.join(problems))
    if not isinstance(name, str) or name not in config['teammates']:
        return error('unknown_teammate')
    role = config['teammates'][name]
    if not role.get('access'):
        return error('config_error', 'A preview requires a supervised role with explicit access.')
    from .context_review import ContextReview, native_runner
    reviewer = native_runner(service.host, role)
    reader = role['access'] == 'read_only' and isinstance(reviewer, ContextReview) and reviewer.supports_role(role)
    try:
        if (role.get('web_research') or role['access'] == 'public_only') and args.keys() & {'source_root', 'read_paths', 'writable_paths'}:
            raise ValueError('Public research accepts no project scope.')
        has_reads = 'read_paths' in args
        local = role['route'] == 'bifrost-local' and bool(bifrost_kind(role))
        writer = codex_writer_role(role) or staged_tool_writer_role(role) or (local and role['access'] == 'scoped_write')
        if has_reads and ('source_root' not in args or (role['route'] != 'agy-acp' and not (reader or writer or local))
                          or role['access'] not in ('scoped_write', 'read_only')):
            raise ValueError('Staged reads require a private AGY, local or native staged role with a source_root.')
        if 'source_root' in args and role['access'] != 'scoped_write' and not has_reads:
            raise ValueError('A read-only source_root requires explicit read_paths.')
        # A legacy inspection-only preview can still inspect preview_root. A real
        # assignment must carry its own repository; config cannot supply it.
        source = project_root(args['source_root']) if 'source_root' in args else config['preview_root']
        writes = args.get('writable_paths', [])
        may_create = 'source_root' in args and (role['route'] == 'agy-acp' or writer)
        paths, root = _scope(role['access'], writes, source, creatable=writes if may_create else ())
        reads = []
        if has_reads:
            reads, root = _scope(role['access'], args['read_paths'], source, reading=True)
            if len(paths + reads) > 64 or set(map(str.casefold, paths)) & set(map(str.casefold, reads)):
                raise ValueError('Specify at most 64 distinct staged files.')
    except ValueError as exc:
        return error('invalid_scope', str(exc))
    except (OSError, RuntimeError):
        return error('invalid_scope', 'Cannot verify a path under preview_root.')
    base = name.removesuffix('_backup')
    native = role['route'] != 'agy-acp'
    unsupported = []
    if native and not (reader or writer or bifrost_kind(role)):
        features = service.host.features()
        unsupported = [key for key in ('route', 'reasoning_effort') if role[key] and not features.get(key)]
    return dict(ok=True, preview_only=True, dispatched=False, teammate=name,
                role=base, variant='primary' if base == name else 'backup', role_hash=role_hash(role),
                goal=goal, board=args.get('board'), kanban_task=args.get('kanban_task'),
                route=role['route'], model=role['model'], reasoning_effort=role['reasoning_effort'],
                access=role['access'], writable_paths=paths, read_paths=reads, preview_root=root, unsupported=unsupported,
                tools=['search_web'] if role.get('web_research') else [], approval='not_granted',
                quota=quota_for(read_snapshot(), role['route'], role['model']),
                execution_blocked=('Dry run; no Bifrost request' if bifrost_kind(role) else
                                   'Dry run; no staged write requested' if writer else
                                   'Dry run; no context review requested' if reader else
                                   'Native tool isolation not verified' if native else 'Dry run; no ACP turn requested'))

MAX_INPUT = 1024 * 1024
MAX_PROMPT_BYTES = 128 * 1024  # Bifrost (local and free) request bodies.
MAX_CODEX_PROMPT_BYTES = 384 * 1024  # Tool-free native readers and staged writers.


class PromptTooLarge(ValueError):
    """The staged request cannot fit without clipping approved inputs."""


def max_prompt_bytes(plan):
    """The UTF-8 JSON request ceiling for this route. Anything not a Codex reader or writer keeps 128 KiB."""
    codex = plan.get('route') in NATIVE_ROUTES and (plan.get('access') == 'read_only' or codex_writer_role(plan))
    return MAX_CODEX_PROMPT_BYTES if codex else MAX_PROMPT_BYTES


def read_input(path):
    """Check the open handle, not just the spelling of the path."""
    prior = check_node(path)
    if not stat.S_ISREG(prior.st_mode) or prior.st_nlink != 1 or prior.st_size > MAX_INPUT:
        raise ValueError('Expected a single-link file of at most 1 MiB.')
    with path.open('rb') as src:
        first = os.fstat(src.fileno())
        if not first.st_ino or first.st_nlink != 1 or not os.path.samestat(prior, first):
            raise ValueError('Input identity changed.')
        data = src.read(MAX_INPUT + 1)
        for last in (prior, os.fstat(src.fileno()), check_node(path)):
            if (not os.path.samestat(first, last) or last.st_nlink != 1 or last.st_size != len(data)
                    or last.st_mtime_ns != first.st_mtime_ns or last.st_mode != first.st_mode):
                raise ValueError('Input changed while reading.')
    return data, first


def approved_inputs(plan):
    """Only declared inputs, never the whole checkout. Exact fixtures carry their own scope."""
    edits = plan.get('edit_plan')
    reads = plan.get('read_paths', [])
    names = plan['writable_paths'] + reads
    if 'edit_plan' in plan:
        if (reads or plan['access'] != 'scoped_write' or not isinstance(edits, list) or not 1 <= len(edits) <= 64):
            raise ValueError('Expected a scoped edit plan.')
        for step in edits:
            if (not isinstance(step, dict) or set(step) != {'path', 'target', 'replacement', 'expect'}
                    or not all(isinstance(v, str) and '\0' not in v for v in step.values())
                    or step['expect'] not in ('edit', 'refuse') or not step['target']
                    or step['target'] == step['replacement']):
                raise ValueError('Invalid exact replacement.')
        if not names or [step['path'] for step in edits if step['expect'] == 'edit'] != names:
            raise ValueError('Edit order must match the approved write list.')
        names = [step['path'] for step in edits]
    if not names:
        return {}, {}
    local = plan['route'] == 'bifrost-local' and bool(bifrost_kind(plan))
    may_create = not edits and (plan['route'] == 'agy-acp' or codex_writer_role(plan) or staged_tool_writer_role(plan) or local)
    creatable = plan['writable_paths'] if may_create else ()
    actual, root = _scope(plan['access'], names, project_root(plan['preview_root']),
                          reading=True, creatable=creatable)
    if actual != names or root != plan['preview_root']:
        raise ValueError('Noncanonical source.')
    snapshots, contents = {}, {}
    codex_reader = plan['route'] in NATIVE_ROUTES and plan['access'] == 'read_only'
    remaining = max_prompt_bytes(plan) if local or codex_reader or codex_writer_role(plan) else None
    for i, name in enumerate(names):
        file = Path(root) / name
        lineage = []
        absent = False
        for node in reversed(Path(name).parents):
            try:
                folder = check_node(Path(root) / node)
            except FileNotFoundError:
                absent = True
                break
            if not stat.S_ISDIR(folder.st_mode):
                raise ValueError('Expected a directory.')
            lineage.append((folder.st_dev, folder.st_ino))
        if not absent:
            try:
                check_node(file)
            except FileNotFoundError:
                absent = True
        if absent:
            if name not in creatable:
                raise ValueError('Missing read input.')
            snapshots[name] = dict(absent=True, identity=hashlib.sha256(repr(lineage).encode()).hexdigest())
            continue
        data, info = read_input(file)
        if remaining is not None:
            remaining -= len(data)
            if remaining < 0:
                raise PromptTooLarge
        text = data.decode('utf-8')
        if '\0' in text:
            raise ValueError('Only UTF-8 text inputs are supported.')
        if edits:
            step = edits[i]
            first = text.find(step['target'])
            if '\0' in text or first < 0 or text.find(step['target'], first + 1) >= 0:
                raise ValueError('Expected exactly one match in a text file.')
        identity = repr((lineage, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_mode))
        snapshots[name] = dict(identity=hashlib.sha256(identity.encode()).hexdigest(),
                               sha256=hashlib.sha256(data).hexdigest())
        contents[name] = data
    return snapshots, contents
