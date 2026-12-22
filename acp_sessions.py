"""Metadata-only continuity for supervised private AGY sessions."""
import hashlib
import json
import os


PRIVATE = ('read_only', 'scoped_write')


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def _digest(value):
    return hashlib.sha256(_json(value).encode('ascii')).hexdigest()


def _scope(plan):
    # project_root and _scope have resolved and checked each component already.
    root = plan.get('preview_root')
    files = {name: None if entry.get('absent') else entry['sha256']
             for name, entry in plan['source_snapshot'].items()}
    return os.path.normcase(root) if root else None, files


def launch_metadata(plan):
    root, files = _scope(plan)
    snapshot = dict(source_root=_digest(root) if root else None, files=files, access=plan['access'])
    return dict(scope_digest=_digest([root, files]), scope_files_json=_json(snapshot),
                session_mode=plan.get('session_mode', 'fresh'), parent_run_id=plan.get('parent_run_id'))


def blind_role(name):
    return name.removesuffix('_backup') in ('reviewer', 'tester')


def continuation(plan, parent, *, explicit):
    """Bind to a scope receipt, never to untrusted card text or a caller-supplied SID."""
    if (not parent or blind_role(plan['teammate']) or plan['route'] != 'agy-acp' or plan['access'] not in PRIVATE
            or plan.get('web_research') or parent['provider'] != 'agy-acp' or parent['status'] != 'succeeded'
            or parent['model'] != plan['model']):
        return None
    sid = parent['acp_session_id']
    if not isinstance(sid, str) or not sid.strip() or not sid.isprintable():
        return None
    root, files = _scope(plan)
    if not root:
        return None
    try:
        old = json.loads(parent['scope_files_json'])
        if (not isinstance(old, dict) or old['access'] not in PRIVATE or old['source_root'] != _digest(root)
                or not isinstance(old['files'], dict) or parent['scope_digest'] != _digest([root, old['files']])):
            return None
    except (ValueError, TypeError, KeyError, RecursionError):
        return None
    if not explicit and (parent['teammate'] != plan['teammate'] or old['access'] != plan['access']
                         or parent['requested_effort'] != plan['reasoning_effort']):
        return None
    changed = sorted(k for k, v in files.items() if k not in old['files'] or old['files'][k] != v)
    # AGY 1.6.1 resume skips the new profile read. Fork even for same-role revisions.
    return dict(fork_session_id=sid, session_mode='forked', parent_run_id=parent['run_id'],
                changed_since_parent=changed)
