"""Publish immutable-by-convention Review bundles, never write to the source checkout."""
import difflib
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from .route_policy import check_node, checked_root


def data_dir(name):
    from hermes_constants import get_hermes_home
    path = checked_root(str(get_hermes_home()))
    for part in ('plugin-data', 'hermes-teammates', name):
        path = path / part
        path.mkdir(mode=0o700, exist_ok=True)
        if checked_root(str(path)) != path:
            raise ValueError('Invalid artifact parent.')
    return path


def unified(name, old, new):
    def lines(data):
        # Git delimits on LF, not the other Unicode splitlines separators.
        parts = data.decode('utf-8').split('\n')
        return [s + '\n' for s in parts[:-1]] + ([parts[-1]] if parts[-1] else [])
    source = '/dev/null' if old is None else 'a/' + name
    for line in difflib.unified_diff(lines(old or b''), lines(new), source, 'b/' + name):
        yield line if line.endswith('\n') else line + '\n\\ No newline at end of file\n'


def save(path, data):
    with path.open('xb') as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    if check_node(path).st_nlink != 1 or path.read_bytes() != data:
        raise ValueError('Artifact verification failed.')
    return hashlib.sha256(data).hexdigest()


def publish(handle, workspace, evidence, cancel):
    if not re.fullmatch(r'tm_[0-9a-f]{12}', handle.run_id) or cancel.is_set():
        raise ValueError('Invalid or cancelled run.')
    root = data_dir('artifacts')
    target = root / handle.run_id
    if target.exists():
        raise FileExistsError('Run already published.')
    original = workspace.sources()
    records, chunks = {}, []
    # Only verified in-memory bytes, never recursively copy the worker directory.
    with tempfile.TemporaryDirectory(dir=root, prefix='.publishing-') as folder:
        temp = Path(folder)
        for name, data in workspace.expected.items():
            if name in workspace.plan.get('read_paths', []):
                if original[name] != data:
                    raise ValueError('Read-only input changed.')
                continue
            path = temp / 'staged' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            old = original.get(name)
            records[name] = dict(before=None if old is None else hashlib.sha256(old).hexdigest(),
                                 after=save(path, data))
            if old != data:
                if name not in workspace.plan['writable_paths']:
                    raise ValueError('Unapproved Review change.')
                chunks.extend(unified(name, old, data))
        diff = ''.join(chunks)
        if not diff:
            raise ValueError('Empty Review patch.')
        digest = save(temp / 'changes.diff', diff.encode('utf-8'))
        manifest = dict(run=handle.run_id, board=handle.board, card=handle.task, claim=handle.claim,
                        diff_sha256=digest, files=records)
        save(temp / 'manifest.json', json.dumps(manifest, sort_keys=True, indent=2).encode('utf-8'))
        workspace.verify()
        if cancel.is_set():
            raise ValueError('Stopped before publication.')
        temp.rename(target)
    # Paths precede all variable-length content so the 4000 character handoff retains them.
    header = f"Review patch: {target / 'changes.diff'}\nStaged: {target / 'staged'}\n"
    if len(header) > 3000:
        raise ValueError('Review path too long.')
    if len(diff) <= 1800 and len(header) + len(diff) < 3500:
        fence = '`' * max(3, 1 + max(map(len, re.findall(r'`+', diff)), default=0))
        header += f'{fence}diff\n{diff}{fence}\n'
    return header + evidence
