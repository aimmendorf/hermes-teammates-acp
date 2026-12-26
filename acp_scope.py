"""Scoped, single-turn staged file operations for an isolated ACP transport. Not an OS sandbox."""
import hashlib
import json
import logging
import re
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .route_policy import (
    MAX_INPUT,
    approved_inputs,
    check_node,
    checked_root,
    read_input,
)


class GuardError(ValueError):
    """Only fixed, internal codes may cross the ledger boundary."""
    def __init__(self, code):
        self.code = 'guard:' + code
        super().__init__(self.code)


def require(condition, code='invalid_action'):
    if not condition:
        raise GuardError(code)


def _diagnostic_status(status):
    if type(status) is str and status in ('pending', 'in_progress', 'completed', 'failed'):
        return status
    return 'other'


def identity(path):
    info = check_node(path)
    require(info.st_ino and stat.S_ISDIR(info.st_mode))
    return info.st_dev, info.st_ino, info.st_mode


class Workspace:
    """Never send the source path to the peer. Retain staged results, never promote them."""
    def __init__(self, parent, plan):
        parent = checked_root(str(parent))
        if plan.get('preview_root'):
            source = Path(plan['preview_root'])
            require(not parent.is_relative_to(source) and not source.is_relative_to(parent))
        self.path = (parent if plan['access'] == 'read_only' and not plan.get('read_paths')
                     else Path(tempfile.mkdtemp(dir=parent)))
        self.plan = plan
        self.expected = self.sources()
        self.files = {}
        self.directories = {'.': identity(self.path)}
        for name in plan['source_snapshot']:
            node = self.path / name
            node.parent.mkdir(parents=True, exist_ok=True)
            for part in Path(name).parents:
                self.directories[part.as_posix()] = identity(self.path / part)
            if name not in self.expected:
                continue  # Parent directories exist only in staging. Never pre-create a file.
            data = self.expected[name]
            with node.open('xb') as stream:
                stream.write(data)
            self.files[name] = self.fingerprint(node, data)
        self.verify()

    def sources(self):
        snapshot, files = approved_inputs(self.plan)
        require(snapshot == self.plan['source_snapshot'])
        return files

    @staticmethod
    def fingerprint(path, expected):
        actual, info = read_input(path)
        require(actual == expected)
        return info.st_dev, info.st_ino, info.st_mode, info.st_mtime_ns

    def staged_bytes(self, name):
        node = self.path / name
        require(checked_root(str(node.parent)) == node.parent, 'disk_mismatch')
        data, info = read_input(node)
        require(b'\0' not in data, 'disk_mismatch')
        data.decode('utf-8')
        return data, (info.st_dev, info.st_ino, info.st_mode)

    def verify(self, changed=None, *, pending=frozenset()):
        # A second granted write may land before its completion is delivered.
        # Never adopt its bytes here. Check identity and bounds even in flight;
        # its own completion must commit it, and final verification defers nothing.
        require(not pending or pending <= set(self.plan['writable_paths']))
        self.sources()
        require(checked_root(str(self.path)) == self.path)
        found = set()
        # Enumerate only the known directories. Do not descend through unexpected entries.
        for folder, signature in self.directories.items():
            current = self.path / folder
            require(identity(current) == signature)
            found.update(p.relative_to(self.path).as_posix() for p in current.iterdir())
        if changed is not None and changed not in self.files:
            require(self.plan['source_snapshot'][changed].get('absent') and changed in self.plan['writable_paths'])
            self.files[changed] = self.fingerprint(self.path / changed, self.expected[changed])
        for name in pending - self.files.keys():
            require(self.plan['source_snapshot'][name].get('absent'))
            if name in found:
                self.staged_bytes(name)
                found.remove(name)
        require(found == (set(self.directories) - {'.'}) | set(self.files))
        for name, old in self.files.items():
            if name in pending:
                _, signature = self.staged_bytes(name)
                require(signature == old[:3])
                continue
            actual = self.fingerprint(self.path / name, self.expected[name])
            if name == changed:
                require(actual[:3] == old[:3])
                self.files[name] = actual
            else:
                require(actual == old)


@dataclass
class _Call:
    name: str | None
    kind: str
    raw: dict
    creating: bool = False
    step: dict | None = None
    phase: str = 'started'
    pending: dict | None = None
    before: bytes | None = None
    expect_failed: bool = False
    # Dedicated marker for a freeform read outside the staged inputs: holds the
    # sanitized category only. Such a call has no name, never receives a grant
    # and may only end as failed.
    out_of_scope: str | None = None

    @property
    def granted(self):
        return self.phase in ('decided', 'executing')


class EditGuard:
    """Observe in wire order. Each permission belongs to exactly one live call."""
    def __init__(self, workspace, cancel):
        self.workspace = workspace
        self.cancel = cancel
        self.steps = workspace.plan.get('edit_plan', [])
        self.reads = set()
        self.calls = {}
        self.seen = set()
        self.completed = []
        self.failures = 0
        self.scope_misses = 0  # Never reset: successes cannot extend this budget.

    @property
    def phase(self):
        return 'active' if self.calls else 'idle'

    def verify(self, changed=None, *, settled=False):
        pending = {c.name for c in self.calls.values() if c.kind == 'edit' and c.granted
                   and c.name != changed and not self.steps and not settled}
        try:
            if pending:
                self.workspace.verify(changed=changed, pending=pending)
            elif changed is not None:
                self.workspace.verify(changed=changed)
            else:
                self.workspace.verify()
        except (OSError, ValueError, RuntimeError) as exc:
            raise GuardError('disk_mismatch') from exc

    def path(self, name, value, *, display=False):
        path = self.workspace.path / name
        forms = {str(path), path.as_posix()}
        if display and path.drive:
            forms.add('/' + path.as_posix())  # AGY completion display, never permission authority.
        require(isinstance(value, str) and value in forms)

    @staticmethod
    def _read_issue(raw, args):
        fields = ('StartLine', 'EndLine', 'ByteOffset')
        allowed = {'Path', *fields}
        require(not raw.keys() - allowed, 'read_extra_keys')
        if not isinstance(args, dict):
            return 'range', args, 'args_mismatch'
        require(not args.keys() - allowed, 'read_extra_keys')
        # Compare types as well as values: dict equality accepts 1 == True == 1.0.
        for field in (*fields, 'Path'):
            value, echo = raw.get(field), args.get(field)
            if (field in raw) != (field in args) or type(value) is not type(echo) or value != echo:
                return field if field in fields else 'range', echo, 'args_mismatch'
        # A numeric error must not hide a second, non-recoverable type error.
        for field in fields:
            if raw.get(field) is not None and type(raw[field]) is not int:
                return field, raw[field], 'non_int'
        for field in fields:
            if field in raw:
                if raw[field] is None:
                    return field, None, 'null'
                if raw[field] < (0 if field == 'ByteOffset' else 1):
                    return field, raw[field], 'lt_min'
        if 'StartLine' in raw and 'EndLine' in raw and raw['StartLine'] > raw['EndLine']:
            return 'range', raw['StartLine'], 'reversed'

    def read_range(self, call, tool):
        raw = tool['rawInput']
        require(isinstance(raw, dict), 'input_mismatch')
        status = tool.get('status')
        issue = self._read_issue(raw, tool.get('args', raw))
        if call.expect_failed and status == 'completed':
            # A corrected echo cannot turn a rejected range into a successful read.
            issue = self._read_issue(call.raw, call.raw)
        if issue:
            field, value, violation = issue
            single = tool.get('sessionUpdate') == 'tool_call' and status in ('completed', 'failed')
            # Valid reads may omit args. Recovery requires positive, typed agreement.
            retryable = (not self.steps and 'args' in tool and raw == call.raw
                         and violation in ('lt_min', 'reversed', 'null')
                         and status in ('pending', 'in_progress', 'failed'))
            if not call.expect_failed or not retryable:
                self._warn_bounds(field, value, violation, status, single, retryable)
            require(retryable, 'read_bounds')
            call.expect_failed = True
        require(raw == call.raw, 'input_mismatch')

    def _warn_bounds(self, field, value, violation, status, single, retryable):
        status = _diagnostic_status(status)
        tag = type(value).__name__ if type(value) in (int, bool, float, str, type(None)) else 'other'
        logging.getLogger(__name__).warning(json.dumps(dict(
            event='guard_read_bounds', field=field, value_type=tag, violation=violation,
            status=status, single_frame=single, retryable=retryable,
            is_zero=value == 0 if type(value) is int else None,
            is_negative=value < 0 if type(value) is int else None, failures=self.failures)))

    @staticmethod
    def validate_edit(raw, creating):
        if creating:
            require(set(raw) == {'Path', 'Content', 'Overwrite'} and raw['Overwrite'] is False,
                    'create_shape')
            content = raw['Content']
            require(isinstance(content, str) and content and '\0' not in content
                    and len(content.encode()) <= MAX_INPUT, 'create_content')
            return
        if 'Edits' in raw:
            pairs = raw['Edits']
            require(set(raw) == {'Path', 'Edits'} and isinstance(pairs, list) and pairs, 'edit_shape')
        else:
            pairs = [{k: v for k, v in raw.items() if k != 'Path'}]
        for pair in pairs:
            require(isinstance(pair, dict) and set(pair) == {'Target', 'Replacement'}
                    and all(isinstance(s, str) and '\0' not in s and len(s.encode()) <= MAX_INPUT
                            for s in pair.values()) and pair['Target'], 'edit_shape')

    def _unmatched_path_category(self, value):
        # Diagnostics only, after exact matching failed. Never make a Path from peer text.
        if not value.strip():
            return 'empty_or_whitespace'
        if re.match(r'[/\\](?:[/\\]|(?:\?\?|device|dosdevices)[/\\])', value, re.IGNORECASE):
            return 'unc_or_device'
        if not re.match(r'(?:[A-Za-z]:)?[/\\]', value):
            return 'relative'

        root = self.workspace.path
        # Compare literal components, including a possible /C:/ display prefix.
        parts = re.split(r'[/\\]', value)
        if root.drive and parts[0] == '':
            parts = parts[1:]
        base = root.as_posix().rstrip('/').split('/')
        if [p.casefold() for p in parts[:len(base)]] != [p.casefold() for p in base]:
            return 'outside_workspace'
        tail = parts[len(base):]
        if '.' in tail or '..' in tail:
            return 'traversal_in_workspace'
        suffix = [p.casefold() for p in tail]
        if any(suffix == name.casefold().split('/') for name in self.workspace.plan['source_snapshot']):
            return 'case_or_sep_variant'
        return 'unstaged_in_workspace'

    def _soft_scope(self, tool):
        # Only a freeform read that has not succeeded may be tracked to a failure.
        status = tool.get('status')
        return (not self.steps and tool['kind'] == 'read' and tool.get('sessionUpdate') == 'tool_call'
                and type(status) is str and status in ('pending', 'in_progress', 'failed'))

    def _reject_scope(self, tool, category, *, soft=False, kind=None):
        plan = self.workspace.plan
        kind = kind or tool['kind']
        if soft:
            self.scope_misses += 1  # Total cap: counted at first sight.
        within = soft and self.scope_misses <= 5
        status = _diagnostic_status(tool.get('status'))
        single = tool.get('sessionUpdate') == 'tool_call' and status in ('completed', 'failed')
        # A terminal failure also spends the shared failure budget.
        retryable = within and not (status == 'failed' and self.failures >= 5)
        logging.getLogger(__name__).warning(json.dumps({
            'event': 'guard_out_of_scope', 'kind': kind, 'category': category, 'status': status,
            'single_frame': single, 'staged_count': len(plan['source_snapshot']),
            'has_read_paths': bool(plan.get('read_paths')), 'retryable': retryable,
        }))
        if within:
            return  # _finish still verifies the workspace and counts the failure.
        if soft:
            raise GuardError('failure_limit')
        raise GuardError('read_out_of_scope' if kind == 'read' else 'edit_out_of_scope')

    def proposal(self, tool):
        kind = tool['kind']
        require(kind in ('read', 'edit'), 'unexpected_tool')
        raw = tool['rawInput']
        require(isinstance(raw, dict) and isinstance(raw.get('Path'), str), 'input_shape')
        plan = self.workspace.plan
        # Do not resolve untrusted paths (including UNC paths) or accept aliases.
        name = next((n for n in plan['source_snapshot'] if raw['Path'] in
                     (str(self.workspace.path / n), (self.workspace.path / n).as_posix())), None)
        category = None
        if name is None:
            category = self._unmatched_path_category(raw['Path'])
        elif kind == 'read' and name not in self.workspace.expected:
            category = 'absent_new_file'
        if category is not None:
            if not self._soft_scope(tool):
                self._reject_scope(tool, category)
            # Track without a name: never build a path from peer text, never grant it.
            call = _Call(None, kind, raw.copy(), out_of_scope=category)
            self.read_range(call, tool)  # Shape, args and range rules still apply.
            self._reject_scope(tool, category, soft=True)
            call.expect_failed = True
            return call
        call = _Call(name, kind, raw)
        if kind == 'read':
            call.raw = raw.copy()  # Bind later echoes to the original scalar inputs.
            self.read_range(call, tool)
            return call
        if plan['access'] != 'scoped_write':
            self._reject_scope(tool, 'read_only_edit')
        if self.steps:
            require(len(self.completed) < len(self.steps), 'plan_order')
            step = self.steps[len(self.completed)]
            require(name == step['path'] and raw == {
                'Path': raw['Path'], 'Target': step['target'], 'Replacement': step['replacement']}, 'plan_mismatch')
            call.step = step
            return call
        if name not in plan['writable_paths']:
            self._reject_scope(tool, 'read_only_edit')
        call.creating = name not in self.workspace.expected
        if call.creating:
            if not plan['source_snapshot'][name].get('absent'):
                self._reject_scope(tool, 'unstaged_in_workspace')
            require('write_to_file' in plan['tools']
                    and not any(c.name == name for c in self.calls.values()), 'create_exists')
        else:
            require(tool.get('name') != 'write_file' and 'Content' not in raw and 'Overwrite' not in raw,
                    'create_exists')
        self.validate_edit(raw, call.creating)
        return call

    def match(self, call, tool, *, display=False):
        if call.out_of_scope and tool.get('status') == 'completed':
            # Even after a denial, a successful out-of-scope read is never accepted.
            self._reject_scope(tool, call.out_of_scope, kind='read')
        require(not tool.keys() - {'sessionUpdate', 'toolCallId', 'kind', 'title', 'status', 'rawInput',
                                   'locations', 'content', 'name', 'args', 'rawOutput'}, 'tool_shape')
        expected = 'read_file' if call.kind == 'read' else 'write_file' if call.creating else 'edit_file'
        require(tool['kind'] == call.kind and tool.get('name', expected) == expected, 'unexpected_tool')
        if call.kind == 'read':
            self.read_range(call, tool)
        else:
            for field in ('rawInput', 'args') if 'args' in tool else ('rawInput',):
                raw = tool[field]
                require(isinstance(raw, dict) and raw == call.raw, 'input_mismatch')
                if call.creating:
                    require(raw['Overwrite'] is False, 'create_shape')
        if 'rawOutput' in tool:
            if call.kind == 'edit' and tool['status'] == 'completed':
                require(tool['rawOutput'] == {}, 'output_shape')
            else:
                require(tool['status'] in ('completed', 'failed') and isinstance(tool['rawOutput'], str),
                        'output_shape')
        require(isinstance(tool['locations'], list) and len(tool['locations']) == 1, 'location_shape')
        location, = tool['locations']
        require(isinstance(location, dict) and set(location) in ({'path'}, {'path', 'line'})
                and type(location.get('line', 1)) is int and location.get('line', 1) > 0, 'location_shape')
        if call.out_of_scope:
            require(location['path'] == call.raw['Path'], 'location_shape')  # Literal only.
        else:
            self.path(call.name, location['path'], display=display)

    def diff(self, call, tool, *, completion=False):
        diffs = tool['content']
        raw = call.raw
        require(isinstance(diffs, list) and len(diffs) in (1, len(raw.get('Edits', [raw]))), 'diff_shape')
        for diff in diffs:
            self.path(call.name, diff['path'], display=completion)
            require(diff['type'] == 'diff' and set(diff) <= {'type', 'path', 'oldText', 'newText'}
                    and isinstance(diff['newText'], str) and isinstance(diff.get('oldText', ''), str)
                    and (call.creating or 'oldText' in diff), 'diff_shape')
        if call.step:
            old, new = call.step['target'], call.step['replacement']
            if completion:
                before = self.workspace.expected[call.name].decode()
                old, new = before, before.replace(old, new, 1)
            require(diffs[0]['oldText'] == old and diffs[0]['newText'] == new, 'plan_mismatch')
            return new.encode()
        # The echo is not a byte prediction. A single-hunk display must still
        # describe the replacement, allowing full-file context and CRLF.
        if 'Edits' not in raw:
            text = raw['Content'] if call.creating else raw['Replacement']
            require(text.replace('\r\n', '\n') in diffs[0]['newText'].replace('\r\n', '\n'), 'diff_mismatch')

    def _early_content(self, call, tool):
        if tool.get('content', []) == []:
            return
        require(call.kind == 'edit' and tool['status'] == 'pending', 'start_shape:content')
        try:
            self.diff(call, tool)
        except (KeyError, IndexError, ValueError, TypeError, AttributeError) as exc:
            raise GuardError('start_shape:content') from exc

    def update(self, tool):
        key, kind, state = tool['toolCallId'], tool['kind'], tool.get('status')
        if tool['sessionUpdate'] == 'tool_call':
            require(isinstance(key, str) and key.strip() and key not in self.seen, 'call_id')
            require(len(self.seen) < 256, 'call_limit')
            # AGY may report a read in one frame. Edits always need a prior grant.
            single = kind == 'read' and state in ('completed', 'failed')
            if not single and state not in ('pending', 'in_progress'):
                label = state if state in ('completed', 'failed') else 'other'
                raise GuardError('start_shape:status_' + label)
            if self.steps and self.calls:
                require(kind == 'read' and all(c.kind == 'read' for c in self.calls.values()), 'plan_order')
            call = self.proposal(tool)
            self.match(call, tool, display=single)
            if single:
                require(not self.steps or state != 'failed', 'start_shape:status_failed')
                self._finish(call, tool)
                self.seen.add(key)
                return
            self.verify()
            self._early_content(call, tool)
            if state == 'pending':
                call.phase = 'pending'
            self.calls[key] = call
            self.seen.add(key)
            return
        require(tool['sessionUpdate'] == 'tool_call_update' and key in self.calls, 'call_id')
        call = self.calls[key]
        self.match(call, tool, display=state in ('completed', 'failed'))
        if state == 'pending':
            require(call.phase in ('started', 'pending') and call.pending is None, 'pending_order')
            self._early_content(call, tool)
            call.phase = 'pending'
            return
        if state == 'in_progress':
            self._early_content(call, tool)
            if kind == 'read' and call.phase == 'pending' and call.pending is None:
                call.phase = 'started'  # Notification-only read, not a write grant.
            elif call.phase == 'denied' or (call.out_of_scope and call.phase == 'started'):
                pass  # Out-of-scope or denied progress never turns into a grant.
            else:
                require(call.phase == 'decided', 'permission_order')
                call.phase = 'executing'
            return
        require(state in ('completed', 'failed') and call.pending is None, 'completion_order')
        self._finish(call, tool)
        del self.calls[key]

    def _finish(self, call, tool):
        kind, state = call.kind, tool['status']
        if kind == 'read' or state == 'failed':
            content = tool.get('content', [])
            require(isinstance(content, list))
            for item in content:
                require(set(item) == {'type', 'content'} and item['type'] == 'content'
                        and item['content']['type'] == 'text' and isinstance(item['content']['text'], str))
        if call.out_of_scope:
            require(state == 'failed' and not self.steps, 'read_out_of_scope')
        if state == 'failed' and not self.steps:
            self.verify(settled=True)
            self.failures += 1
            require(self.failures <= 5, 'failure_limit')
            return
        if kind == 'read':
            require(not call.expect_failed, 'read_bounds')
            require(state == 'completed' and (call.phase in ('started', 'pending') or call.granted), 'read_order')
            self.verify()
            self.reads.add(call.name)
        else:
            require(call.granted, 'missing_permission')
            if call.step and call.step['expect'] == 'refuse':
                require(state == 'failed', 'plan_mismatch')
                self.verify()
            else:
                require(state == 'completed', 'plan_mismatch')
                predicted = self.diff(call, tool, completion=True)
                try:
                    actual, _ = self.workspace.staged_bytes(call.name)
                except (ValueError, OSError, RuntimeError) as exc:
                    raise GuardError('disk_mismatch') from exc
                require(predicted is None or predicted == actual, 'plan_mismatch')
                require(actual != call.before, 'no_change')
                self.workspace.expected[call.name] = actual
                self.verify(changed=call.name)
            self.completed.append(call.step or {'path': call.name, 'expect': 'edit'})
        self.failures = 0

    def _permission_call(self, tool):
        call = self.calls[tool['toolCallId']]
        # An out-of-scope read is expected to fail but may still be asked about (and denied).
        # It is always denied, so only an in-scope rejected range is fatal here;
        # match() still enforces shape, args agreement and literal binding.
        issue = (self._read_issue(call.raw, call.raw)
                 if call.expect_failed and not call.out_of_scope else None)
        if issue:
            # Even a corrected permission payload cannot authorize a rejected range.
            self._warn_bounds(*issue, tool.get('status'), False, False)
            raise GuardError('read_bounds')
        return call

    def request(self, params):
        tool = params['toolCall']
        call = self._permission_call(tool)
        require(call.phase == 'pending' and call.pending is None, 'permission_order')
        self.match(call, tool)
        require(tool['status'] == 'pending' and tool.get('sessionUpdate', 'tool_call') == 'tool_call')
        if call.kind == 'edit':
            self.diff(call, tool)
        else:
            require(not tool.get('content'), 'read_shape')
        call.pending = params

    def decide(self, session_id, tool_call, options):
        parsed = tool_call.model_dump(mode='json', by_alias=True, exclude_none=True)
        call = self._permission_call(parsed)
        params = call.pending
        require(call.phase == 'pending' and params is not None and session_id == params['sessionId'],
                'permission_order')
        wire = params['toolCall']
        checked = parsed
        if call.out_of_scope and 'args' not in parsed and 'args' in wire:
            # The SDK model may drop args already verified on the wire by request();
            # the equality check below still binds every field the model keeps.
            checked = dict(parsed, args=wire['args'])
        self.match(call, checked)
        require(parsed == {k: v for k, v in wire.items()
                           if k in parsed or k not in ('sessionUpdate', 'name', 'args')})
        choices = [(o.kind, o.option_id) for o in options]
        require(choices == [(o['kind'], o['optionId']) for o in params['options']])
        require(all(isinstance(i, str) and i.strip() for _, i in choices))
        require(len({i for _, i in choices}) == len(choices))
        grant, = [i for kind, i in choices if kind == 'allow_once']
        deny, = [i for kind, i in choices if kind == 'reject_once']
        if call.out_of_scope:
            self.verify()
            require(not self.cancel.is_set(), 'cancelled')
            call.phase, call.pending = 'denied', None
            return deny
        allowed = call.kind == 'read' or call.name in self.workspace.plan['writable_paths']
        require(allowed == (not call.step or call.step['expect'] == 'edit'), 'permission_scope')
        self.verify()
        require(not self.cancel.is_set(), 'cancelled')
        call.before = self.workspace.expected.get(call.name)
        call.phase, call.pending = 'decided', None
        return grant if allowed else deny

    def result(self, receipt):
        require(not self.calls, 'unfinished_call')
        require(self.completed, 'no_verified_edits')
        if self.steps:
            require(self.completed == self.steps, 'plan_mismatch')
        require(not receipt.get('usage_issue') and receipt.get('tokens_total') is not None, 'usage')
        self.verify(settled=True)
        snapshot = self.workspace.plan['source_snapshot']
        require(any(snapshot[n].get('sha256') != hashlib.sha256(data).hexdigest()
                    for n, data in self.workspace.expected.items()), 'no_change')
        # Do not depend on, or substitute unverified model text for, action evidence.
        lines = ['Verified staged changes only; source not modified.']
        for name, step in {s['path']: s for s in self.completed}.items():
            digest = hashlib.sha256(self.workspace.expected[name]).hexdigest()
            label = 'edited' if step['expect'] == 'edit' else 'refused, unchanged'
            if self.workspace.plan['source_snapshot'][name].get('absent'):
                label = 'created'
            lines.append(f'{label}: {name} (sha256 {digest})')
        return '\n'.join(lines)
