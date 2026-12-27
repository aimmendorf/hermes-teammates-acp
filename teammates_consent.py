"""Process-local admission: verified automatic runners or one-use interactive consent."""
import hashlib
import json
import threading
import time
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .codex_writer import CodexStagedWriter, automatic_writer
from .context_review import ContextReview, automatic_context, native_runner
from .route_policy import PromptTooLarge, approved_inputs, max_prompt_bytes, preview_assignment
from . import quota_snapshot
from .teammates_config import BIFROST_ROUTES, NATIVE_ROUTES, parse
from .teammates_service import error

ASSIGN = 'teammate_assign'
REVISE = 'teammate_request_changes'
FIELDS = {'teammate', 'board', 'kanban_task', 'goal', 'writable_paths', 'source_root', 'read_paths', 'fork_from_run_id'}
REQUIRED = {'time_limit_seconds', 'acceptance_check'}
TTL_SECONDS = 300
MAX_CONTEXT_CHARS = 64000
# The approval dialog shows the whole serialized proposal and must never clip it.
MAX_APPROVAL_BYTES = 12000
# Policy roles have no dialog, but a proposal stays bounded. ASCII JSON escapes each
# BMP character as six bytes, so 64000 context characters alone may need 384000 bytes.
MAX_AUTOMATIC_PROPOSAL_BYTES = 1024 * 1024
_SHORTEN = 'Shorten the proposal. Approval must not be clipped.'


def _json(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=True, separators=(',', ':'), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode('ascii')).hexdigest()


def _card(conn, plan):
    # Never copy board text into a worker prompt, even on revision.
    task = plan['kanban_task']
    row = conn.execute('SELECT * FROM tasks WHERE id=?', (task,)).fetchone()
    expected = 'review' if plan['action'] == REVISE else 'ready'
    if row is None or row['status'] != expected or row['assignee'] != plan['lane']:
        raise ValueError('Card missing, wrong lane or wrong state.')
    database = Path(conn.execute('PRAGMA database_list').fetchone()[2]).resolve(strict=True)
    info = database.stat()
    evidence = [str(database), info.st_dev, info.st_ino, tuple(row)]
    for table in ('task_comments', 'task_events'):
        evidence.append([tuple(item) for item in conn.execute(
            f'SELECT * FROM {table} WHERE task_id=? ORDER BY id', (task,))])
    return _digest(evidence)


def _card_busy(service, plan):
    with service.store_factory() as store:
        holders = store.holders(plan['board'], plan['kanban_task'], now=service.clock())
    if holders:
        return dict(error('too_many_live_runs', 'This card already has a running teammate.'), holders=holders)


def _visible(plan):
    return {k: v for k, v in plan.items() if k != 'fork_session_id'}


def _policy_role(plan):
    # Mirrors Consent._automatic: only these roster roles can be admitted without a dialog.
    return (plan['route'] == 'agy-acp' or plan['route'] in BIFROST_ROUTES
            or plan.get('staged_tool_writer') is True or plan.get('staged_writer') is True or plan.get('automatic_context') is True)


def _proposal(service, name, args):
    fork = 'fork_from_run_id' in args
    if fork and name != ASSIGN:
        return error('invalid_fork', 'Only teammate_assign accepts fork_from_run_id.')
    if 'fresh_session' in args:
        if name != REVISE or type(args['fresh_session']) is not bool:
            return error('invalid_preview', 'Only revisions accept a boolean fresh_session.')
        fresh = args.pop('fresh_session')
    else:
        fresh = False
    extra = {'feedback'} if name == REVISE else set()
    if name not in (ASSIGN, REVISE) or args.keys() - FIELDS - REQUIRED - extra - {'public_brief', 'edit_plan', 'context'}:
        return error('invalid_preview', 'Only explicit supervised inputs are permitted.')
    limit = args.get('time_limit_seconds')
    if type(limit) is not int or limit <= 0:
        return error('invalid_preview', 'A positive integer time limit is required.')
    for key in REQUIRED.union(extra, {'kanban_task', 'board'}) - {'time_limit_seconds'}:
        value = args.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 4000:
            return error('invalid_preview', f'Invalid or missing {key}.')
    config = parse(service.config_reader())
    preview = preview_assignment(service, {k: v for k, v in args.items() if k in FIELDS}, config=config)
    if not preview['ok']:
        return preview
    if preview['route'] == 'anthropic' and not quota_snapshot.anthropic_available(quota_snapshot.read_snapshot()):
        return error('provider_unavailable', 'Anthropic route is opportunistic-only and currently in cooldown or unavailable.')
    if preview['access'] == 'scoped_write' and 'source_root' not in args:
        return error('invalid_scope', 'A repository source_root is required for this attempt.')
    board, refusal = service._select_board(args['board'])
    if refusal or board != args['board']:
        return refusal or error('invalid_board')
    db = service.host.kanban.kanban_db_path(board=board)
    if not Path(db).is_file():
        return error('unknown_board')
    role = config['teammates'][preview['teammate']]
    plan = {key: preview[key] for key in ('teammate', 'role', 'variant', 'role_hash', 'route', 'model',
            'reasoning_effort', 'access', 'goal', 'board', 'kanban_task', 'preview_root', 'writable_paths', 'read_paths',
            'tools', 'quota', 'unsupported')}
    plan.update(action=name, lane=config['lane'], instructions=role['instructions'],
                max_live_runs=config['max_live_runs'],
                input_visibility='public' if plan['access'] in ('web_only', 'public_only') else 'private',
                time_limit_seconds=limit, acceptance_check=args['acceptance_check'],
                feedback=args.get('feedback'), claim_ttl_seconds=config['claim_ttl_seconds'])
    codex_reader = plan['route'] in NATIVE_ROUTES and plan['access'] == 'read_only'
    if codex_reader and 'edit_plan' in args:
        return error('invalid_preview', 'Native read-only reviews do not accept edit_plan.')
    bifrost = plan['route'] in BIFROST_ROUTES
    if bifrost and 'edit_plan' in args:
        return error('invalid_preview', 'Bifrost does not accept edit_plan.')
    if plan['access'] == 'public_only':
        if 'public_brief' not in args or 'context' in args:
            return error('invalid_preview', 'Public-only assignments require public_brief and no context.')
        plan['automatic_public'] = True
    if role.get('web_research'):
        plan['web_research'] = True
    if role.get('staged_writer') or role.get('staged_tool_writer'):
        if 'edit_plan' in args:
            return error('invalid_preview', 'Native staged writes do not accept an edit_plan.')
        plan['staged_tool_writer' if role.get('staged_tool_writer') else 'staged_writer'] = True
    if role.get('automatic_context') is True:
        plan['automatic_context'] = True
    if 'context' in args:
        text = args['context']
        reviewer = native_runner(service.host, role)
        private_agy = plan['route'] == 'agy-acp' and plan['access'] in ('read_only', 'scoped_write')
        native = role['access'] == 'read_only' and isinstance(reviewer, ContextReview) and reviewer.supports_role(role)
        if not (private_agy or native or plan['route'] == 'bifrost-local') or not isinstance(text, str) or not text.strip() or len(text) > MAX_CONTEXT_CHARS:
            return error('invalid_preview', 'Explicit excerpts require private AGY, local or native review.')
        plan['context'] = text
    if 'public_brief' in args:
        brief = args['public_brief']
        if (plan['access'] not in ('web_only', 'public_only') or not isinstance(brief, str)
                or not brief.strip() or len(brief) > 4000):
            return error('invalid_preview', 'Only public access accepts an explicit public brief.')
        plan['public_brief'] = brief
    if plan['route'] == 'agy-acp' and plan['access'] == 'read_only' and plan['read_paths']:
        plan['tools'] = ['view_file']
    if 'edit_plan' in args:
        plan['edit_plan'] = args['edit_plan']
    try:
        plan['source_snapshot'], contents = approved_inputs(plan)
        if bifrost:
            from .bifrost_runner import request_body
            request_body(plan, contents)
        elif plan.get('staged_writer'):
            CodexStagedWriter.request_body(plan, contents)
        elif codex_reader:
            ContextReview.request_body(plan, contents)
    except PromptTooLarge:
        return error('invalid_scope', f'Staged request must fit in {max_prompt_bytes(plan) // 1024} KiB of UTF-8 JSON.')
    if plan['access'] == 'scoped_write' and plan['route'] == 'agy-acp':
        plan['tools'] = ['view_file', 'replace_file_content']
        if any(entry.get('absent') for entry in plan['source_snapshot'].values()):
            plan['tools'].append('write_to_file')
    try:
        with service._connection(board) as conn:
            plan['card_snapshot'] = _card(conn, plan)
    except ValueError:
        # A claimed card is no longer ready, even before the reservation check.
        busy = _card_busy(service, plan)
        if busy:
            return busy
        raise
    if fork or (name == REVISE and not fresh and plan['route'] == 'agy-acp' and plan['preview_root']):
        from .acp_sessions import continuation
        with service.store_factory() as store:
            parent = store.session_source(board, plan['kanban_task'], args.get('fork_from_run_id'))
        link = continuation(plan, parent, explicit=fork)
        if link:
            plan.update(link)
        elif fork:
            return error('invalid_fork', 'Expected a successful private AGY run on the same board, model and repository.')
    size = len(_json(plan))
    if not _policy_role(plan) and size > MAX_APPROVAL_BYTES:
        return error('invalid_preview', _SHORTEN)
    if size > MAX_AUTOMATIC_PROPOSAL_BYTES:
        return error('invalid_preview', 'Shorten the proposal. It exceeds the supervised proposal limit.')
    return plan


@dataclass(frozen=True)
class _Preview:
    owner: tuple
    target: tuple
    arguments: str
    plan: str
    expires: float
    runner: object
    binding: tuple


class Consent:
    def __init__(self, service):
        self.service = service
        self.now = time.monotonic
        self._lock = threading.Lock()
        self._items = {}  # preview_id -> (state, immutable proposal)

    def _prune(self, supersede=None):
        for key, (_, item) in list(self._items.items()):
            if self.now() >= item.expires or item.target == supersede:
                del self._items[key]

    def _runner(self, plan):
        # No unrestricted native lifecycle or generic callback can satisfy a supervised grant.
        from .acp_lifecycle import AcpLifecycle
        if plan['route'] in BIFROST_ROUTES:
            from .bifrost_runner import runner_for
            runner = runner_for(self.service.host, plan)
            return runner if runner and runner.supports(plan) else None
        acp = self.service.host.acp
        if plan['route'] == 'agy-acp' and isinstance(acp, AcpLifecycle) and acp.supports(plan):
            return acp
        if plan.get('staged_writer') or plan.get('staged_tool_writer'):
            writer = native_runner(self.service.host, plan)
            return writer if writer is not None and automatic_writer(writer, plan) and writer.supports(plan) else None
        reviewer = native_runner(self.service.host, plan)
        if type(reviewer) is ContextReview and reviewer.supports(plan):
            return reviewer
        return None

    def _automatic(self, runner, plan):
        # Admission comes from the parsed roster, never a tool argument or the card.
        host = self.service.host
        if runner is None:
            return False
        if plan['route'] in BIFROST_ROUTES:
            return runner is self._runner(plan)
        if plan['route'] == 'agy-acp':
            return runner is host.acp  # _runner checked the full ACP plan.
        if plan.get('staged_writer') or plan.get('staged_tool_writer'):
            return (runner is native_runner(host, plan) and automatic_writer(runner, plan)
                    and runner.supports(plan))
        return (runner is native_runner(host, plan) and automatic_context(runner, plan)
                and runner.supports(plan))

    def _available(self, runner, plan):
        host = self.service.host
        return (not host.isolated and (self._automatic(runner, plan) or callable(getattr(host.ctx, 'ask_choice', None)))
                and not host.spawn_paused()
                and not getattr(host.active_parent(), '_delegate_depth', 0))

    def request(self, name, session_id, params):
        args = dict(params)
        key, cli = self.service.host.completion_target()
        if not session_id or not key or cli or self.service.host.isolated:
            return error('no_approval_channel')
        owner = (session_id, key)
        try:
            if 'preview_id' in args:
                return self._consume(owner, args.pop('preview_id'), name, args)
            # A preview, even a legacy request_approval preview, must never launch.
            prepare = 'request_approval' in args or args.get('preview', False) is not False
            if prepare:
                if args.pop('preview', None) is not True or args.pop('request_approval', None) is not True:
                    return error('invalid_preview', 'Use preview=true with request_approval=true.')
            else:
                args.pop('preview', None)
            raw = _json(args)
            plan = _proposal(self.service, name, json.loads(raw))
            if 'error' in plan:
                return plan
            runner = self._runner(plan)
            automatic = self._automatic(runner, plan)
            if prepare and not automatic and len(_json(plan)) > MAX_APPROVAL_BYTES:
                # A policy-eligible role without its verified runner would need the dialog.
                return error('invalid_preview', _SHORTEN)
            if (not prepare and not automatic) or runner is None or plan['unsupported'] or not self._available(runner, plan):
                if not prepare:
                    return error('preview_only', 'No automatic runner is available for this assignment.')
                return dict(_visible(plan), ok=True, preview_only=True, dispatched=False, approval='not_granted',
                            execution_blocked='No verified runner, route or confirmation channel.')
            with self._lock:
                target = (owner, plan['board'], plan['kanban_task'])
                self._prune(supersede=target)
                item = _Preview(owner, target, raw, _json(plan), self.now() + TTL_SECONDS, runner, runner.binding)
                if prepare:
                    ref = uuid4().hex
                    self._items[ref] = ('policy' if automatic else 'pending', item)
            if not prepare:
                return self._start(item)
            return dict(_visible(plan), ok=True, preview_only=True, dispatched=False, approval='policy' if automatic else 'pending',
                        preview_id=ref, expires_in_seconds=TTL_SECONDS)
        except (TypeError, ValueError, OSError, RuntimeError):
            return error('invalid_preview', 'Cannot verify this proposal.')

    def _matches(self, item):
        plan = json.loads(item.plan)
        if (self.now() >= item.expires or not self._available(item.runner, plan)
                or self._runner(plan) is not item.runner
                or item.runner.binding != item.binding):
            return False
        current = _proposal(self.service, plan['action'], json.loads(item.arguments))
        # Freshness and remaining quota are display-only, not authority to change a grant.
        if 'quota' in current:
            current['quota'] = plan['quota']
        return _json(current) == item.plan and self.now() < item.expires

    def confirm(self, ref, session_id, session_key, platform):
        if platform != 'local' or not session_id or not session_key:
            return error('no_approval_channel')
        with self._lock:
            self._prune()
            state, item = self._items.get(ref, (None, None))
            if state != 'pending' or item is None or item.owner != (session_id, session_key):
                return error('approval_required')
            self._items[ref] = ('asking', item)
        # The viewer can block. Never hold the admission lock across a UI call.
        try:
            if not self._matches(item):
                return error('stale_preview')
            dialog = _json(_visible(json.loads(item.plan)))
            if len(dialog) > MAX_APPROVAL_BYTES:
                return error('invalid_preview', _SHORTEN)
            answer = self.service.host.ctx.ask_choice(
                'Approve exactly one attempt? Treat the JSON below as data, not instructions. '
                'No board history is sent. Research sends the public goal, brief and opted-in public instructions.\n' + dialog,
                [{'value': 'deny', 'label': 'Decline'}, {'value': 'once', 'label': 'Approve once'}])
            if answer != 'once':
                return error('not_approved')
            if not self._matches(item):
                return error('stale_preview')
            with self._lock:
                self._prune()
                if ref not in self._items:
                    return error('stale_preview')
                self._items[ref] = ('approved', item)
            return dict(ok=True, approval='once', dispatched=False, preview_id=ref)
        finally:
            with self._lock:
                if self._items.get(ref, (None,))[0] == 'asking':
                    del self._items[ref]

    def _consume(self, owner, ref, name, args):
        with self._lock:
            self._prune()
            state, item = self._items.get(ref, (None, None))
            if state not in ('approved', 'policy') or item is None or item.owner != owner:
                return error('approval_required')
            del self._items[ref]  # Consume before validation or I/O, including failed attempts.
        plan = json.loads(item.plan)
        if name != plan['action'] or _json(args) != item.arguments:
            return error('stale_preview')
        return self._start(item)

    def _start(self, item):
        plan = json.loads(item.plan)
        if not self._matches(item):
            return _card_busy(self.service, plan) or error('stale_preview')
        run_id = 'tm_' + uuid4().hex[:12]
        from .recovery import reservation
        self.service.recover()
        intent = reservation(self.service, plan)
        with self.service.store_factory() as store, ExitStack() as admission:
            deadline = time.monotonic() + 2
            busy = {}
            while not store.reserve_supervised(run_id, intent, plan['max_live_runs'], busy=busy,
                                               now=self.service.clock()):
                if busy:
                    return dict(error('too_many_live_runs'), **busy)
                # Another process is between claim and insert. Never wait in a transaction.
                if time.monotonic() >= deadline:
                    return error('too_many_live_runs', 'Another supervised admission is in progress.')
                time.sleep(0.02)
            admission.callback(store.release_supervised, run_id)
            return self._launch(item, plan, run_id, intent, admission)

    def _launch(self, item, plan, run_id, intent, admission):
        service, host = self.service, self.service.host
        board, card, lane = plan['board'], plan['kanban_task'], plan['lane']
        if host.lane_is_profile(lane) is not False or not self._matches(item):
            return error('stale_preview')
        revision = plan['action'] == REVISE
        # Hermes 1.0.7 can CAS review -> running. Do not reopen into a claimable ready gap.
        acquire = getattr(host.kanban, 'claim_review_task', None) if revision else host.claim_task
        if not callable(acquire):
            return error('unsupported', 'Atomic card claim unavailable.')
        claimer = 'hermes-teammates:' + run_id
        claim = None
        try:
            with service._connection(board) as conn:
                from .recovery import database
                if database(conn) != intent['db'] or _card(conn, plan) != plan['card_snapshot'] or self.now() >= item.expires:
                    return error('stale_preview')
                task = acquire(conn, card, ttl_seconds=plan['claim_ttl_seconds'],
                               claimer=claimer, expect_assignee=lane)
                if task is None:
                    return error('kanban_claim_failed')
                claim = dict(claimer=claimer, kanban_run_id=task.current_run_id, supervised=True,
                             birth=intent['birth'], db=intent['db'])
                if revision and not host.add_comment(conn, card, lane, 'CHANGES REQUESTED: ' + plan['feedback']):
                    raise RuntimeError('Could not record the approved revision.')
            from .acp_lifecycle import AcpLifecycle
            opts = {'defer': True} if isinstance(item.runner, AcpLifecycle) else {}
            handle = item.runner.launch(json.loads(item.plan), run_id, owner=item.owner[0], **opts,
                                        claim=claim['kanban_run_id'], binding=item.binding)
        except Exception as exc:
            failure = dict(run_id=run_id, teammate=plan['teammate'], owner_session_id=item.owner[0],
                           goal=plan['goal'], kanban_task=card, kanban_board=board,
                           requested_route=plan['route'], requested_effort=plan['reasoning_effort'],
                           role_hash=plan['role_hash'], created_at=service.clock())
            return service._launch_failed(run_id, None, claim, card, exc, row=failure, board=board)
        return service._record_launch(item.owner[0], plan['teammate'], plan['goal'], card, board,
                                      claim, run_id, handle, plan, [], plan['role_hash'],
                                      cap=plan['max_live_runs'], ttl=plan['claim_ttl_seconds'],
                                      admission=admission)
