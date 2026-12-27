"""One supervised attempt, with admission before starting any worker."""
import asyncio
import contextvars
import hashlib
import json
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from .teammates_config import BIFROST_MODES, NATIVE_ROUTES

SUPERVISED = {
    'teammates.acp.v1': 'agy-acp',
    **{f'{prefix}.{mode}.v1': route for route, prefix in NATIVE_ROUTES.items() for mode in ('review', 'writer')},
    'teammates.codex_tools.v1': 'openai-codex',
    **{kind: route for (route, _), (_, kind) in BIFROST_MODES.items()},
}


@dataclass(frozen=True)
class AcpHandle:
    subagent_id: str
    run_id: str
    owner: str
    board: str
    task: str
    claim: int
    model: str
    effort: str | None
    provider: str = 'agy-acp'
    kind: str = 'teammates.acp.v1'


    def matches(self, row):
        claim = json.loads(row['kanban_claim'] or '{}')
        return (self.kind in SUPERVISED and SUPERVISED[self.kind] == self.provider
                and self.provider == row['provider'] == row['requested_route']
                and self.run_id == row['run_id'] and self.owner == row['owner_session_id']
                and self.model == row['model'] and self.effort == row['requested_effort']
                and self.subagent_id == row['subagent_id'] and self.board == row['kanban_board']
                and self.task == row['kanban_task'] and claim.get('supervised') is True
                and self.claim == claim['kanban_run_id'] and vars(self) == json.loads(row['handle_json']))


class Refused(Exception):
    """Fixed diagnostics only. Never persist raw peer errors or reasoning."""


def _counts(usage):
    return dict(tokens_input=usage.input_tokens, tokens_output=usage.output_tokens,
                tokens_cache_read=usage.cached_read_tokens, tokens_cache_write=usage.cached_write_tokens,
                tokens_reasoning=usage.thought_tokens, tokens_total=usage.total_tokens)


def _issue(counts):
    if any(n is not None and (type(n) is not int or not 0 <= n <= 2**63 - 1) for n in counts.values()):
        return 'invalid_count'
    # The reported total includes caches. Thought tokens are already in output.
    parts = [counts[k] for k in ('tokens_input', 'tokens_output', 'tokens_cache_read', 'tokens_cache_write')]
    if None not in parts and sum(parts) != counts['tokens_total']:
        return 'inconsistent_total'
    return 'incomplete' if None in counts.values() else None


class _Usage:
    def __init__(self, previous=None):
        self.previous = previous
        self.latest = None
        self.invalid_update = False
        self.invalid_final = False
        self.final = None

    def receive(self, raw, *, final=False):
        from acp.schema import Usage
        try:
            counts = _counts(Usage.model_validate(raw, strict=True))
            if _issue(counts) == 'invalid_count':
                raise ValueError
            if final:
                self.final = counts
            elif _issue(counts) == 'inconsistent_total':
                raise ValueError
            else:
                self.latest = counts  # Snapshot, not a delta. Repeats replace, never add.
        except (TypeError, ValueError):
            if final:
                self.invalid_final = True
            else:
                self.invalid_update = True

    def require_final(self):
        if not self.final or self.receipt()['usage_issue']:
            raise Refused('No verified final research usage')

    def receipt(self):
        current = self._receipt()
        if self.previous is None:
            return current
        # Only two distinct ACP prompts; snapshots within each are still replacements.
        if current['usage_issue'] or not self.final:
            return dict(self.previous, usage_source='partial', usage_issue='incomplete_second_turn')
        total = {key: value + self.final[key] for key, value in self.previous.items()}
        return dict(total, usage_source='final', usage_issue=_issue(total))

    def _receipt(self):
        if self.invalid_final:
            return dict(usage_source='missing', usage_issue='invalid_final')
        counts = self.final or self.latest
        if counts is None:
            return dict(usage_source='missing', usage_issue='invalid_update' if self.invalid_update else 'missing')
        issues = []
        if issue := _issue(counts):
            issues.append(issue)
        if self.final and self.latest and any(value is not None and self.latest[k] is not None
                                              and value != self.latest[k] for k, value in self.final.items()):
            issues.append('conflict')
        if self.invalid_update:
            issues.append('invalid_update')
        return dict(counts, usage_source='final' if self.final else 'turnUsage', usage_issue=','.join(issues) or None)


class _Client:
    def __init__(self):
        self.session = None
        self.active = False
        self.text = []
        self.usage = _Usage()
        self.request_id = self.response_id = None
        self.violation = False
        self.violation_reason = None
        self.confirmed_options = None
        self.guard = None
        self.on_violation = None

    def fail(self, reason='guard:protocol', exc=None):
        from .acp_scope import GuardError
        if not self.violation_reason:
            self.violation_reason = exc.code if isinstance(exc, GuardError) else reason
        self.violation = True

    def refusal(self):
        return Refused('Unverified ACP turn: ' + (self.violation_reason or 'guard:protocol'))

    def arm(self, options):
        # AGY may send the setter's notification after its response. Compare the
        # entire snapshot, including the choices, not just the model name.
        self.confirmed_options = [option.model_dump(mode='json', by_alias=True, exclude_none=True)
                                  for option in options.values()]
        self.active = True

    def observe(self, event):
        try:
            self._observe(event)
        finally:
            if self.violation and self.on_violation:
                self.on_violation()

    def _observe(self, event):
        # The SDK dispatches notifications asynchronously. Observe in wire order so a
        # result in the same read as the last update cannot overtake that update.
        msg = event.message
        if event.direction.value != 'incoming':
            if msg.get('method') == 'session/prompt':
                self.request_id = msg['id']
            return
        if 'method' in msg and 'id' in msg:
            try:
                params = msg['params']
                if (self.active and self.guard and msg['method'] == 'session/request_permission'
                        and params['sessionId'] == self.session and not self.violation):
                    self.guard.request(params)
                else:
                    self.fail()
            except (KeyError, ValueError, TypeError, IndexError, AttributeError, OSError, RuntimeError) as exc:
                self.fail('guard:permission', exc)
            return
        if not self.active:
            if msg.get('method') == 'session/update':
                params = msg.get('params') or {}
                update = params.get('update') if isinstance(params, dict) else None
                if isinstance(update, dict) and update.get('sessionUpdate') in ('tool_call', 'tool_call_update'):
                    self.fail()
            return
        if 'method' not in msg and 'id' in msg:
            # Exactly one outstanding client request during this window. Do not let
            # notifications after its reply alter the output or fallback snapshot.
            self.active = False
            self.response_id = msg['id']
            result = msg.get('result')
            if isinstance(result, dict) and result.get('usage') is not None:
                self.usage.receive(result['usage'], final=True)
            return
        if msg.get('method') != 'session/update':
            return
        try:
            params = msg['params']
            if params['sessionId'] != self.session:
                if self.guard:
                    self.fail()
                return
            update = params['update']
            kind = update['sessionUpdate']
            if kind == 'usage_update':
                meta = update.get('_meta') or {}
                agy = meta.get('antigravity') if isinstance(meta, dict) else None
                if isinstance(agy, dict) and 'turnUsage' in agy:
                    self.usage.receive(agy['turnUsage'])
            elif kind == 'agent_message_chunk' and update['content']['type'] == 'text':
                text = update['content']['text']
                if not isinstance(text, str):
                    raise ValueError
                self.text.append(text)
            elif kind == 'config_option_update':
                if not self.confirmed_options or update != {
                    'sessionUpdate': kind, 'configOptions': self.confirmed_options,
                }:
                    self.fail()
            elif kind in ('tool_call', 'tool_call_update') and self.guard and not self.violation:
                self.guard.update(update)
            elif kind in ('tool_call', 'tool_call_update', 'current_mode_update'):
                self.fail()
        except (KeyError, ValueError, TypeError, AttributeError, IndexError, OSError, RuntimeError) as exc:
            self.fail('guard:update_shape', exc)

    async def session_update(self, **kwargs):
        pass  # Consumed by the ordered observer.

    async def request_permission(self, session_id, tool_call, options, **kwargs):
        from acp.schema import RequestPermissionResponse
        if self.active and self.guard and not self.violation and session_id == self.session:
            try:
                selection = self.guard.decide(session_id, tool_call, options)
                return RequestPermissionResponse.model_validate({
                    'outcome': {'outcome': 'selected', 'optionId': selection}})
            except (KeyError, TypeError, ValueError, IndexError, AttributeError, OSError, RuntimeError) as exc:
                self.fail('guard:permission', exc)
        self.fail('guard:permission')
        return RequestPermissionResponse.model_validate({'outcome': {'outcome': 'cancelled'}})

    async def read_text_file(self, **kwargs):
        raise PermissionError('No filesystem access')

    write_text_file = read_text_file


def _choices(option):
    return [v.value for opt in option.options for v in getattr(opt, 'options', [opt])]


def _options(response):
    result = {}
    for option in response.config_options or ():
        if option.id not in ('model', 'thought_level', 'mode'):
            continue
        if option.id in result or option.type != 'select':
            raise Refused('Ambiguous ACP configuration')
        if _choices(option).count(option.current_value) != 1:
            raise Refused('ACP selection is missing or ambiguous')
        result[option.id] = option
    if len(result) != 3 or result['mode'].current_value != 'default':
        raise Refused('Missing configuration or non-default mode')
    return result


async def _select(conn, session, options, key, value):
    if _choices(options[key]).count(value) != 1:
        raise Refused('Requested ACP option unavailable')
    reply = await conn.set_config_option(config_id=key, session_id=session, value=value)
    updated = _options(reply)
    if updated[key].current_value != value:
        raise Refused('ACP option readback failed')
    return updated


async def _restore_selection(conn, sid, options, original):
    async def restore(current):
        for key in ('model', 'thought_level'):
            current = await asyncio.wait_for(
                _select(conn, sid, current, key, original[key]), timeout=1)
        if any(current[k].current_value != v for k, v in original.items()):
            raise Refused('ACP selection could not be restored')

    # A stop or deadline can arrive *inside* finally. Keep the connection open
    # until both bounded setters finish, then propagate the interruption.
    cleanup = asyncio.create_task(restore(options))
    interrupted = None
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError as exc:
            interrupted = exc
    cleanup.result()
    if interrupted is not None:
        raise interrupted


@dataclass
class _Attempt:
    handle: AcpHandle
    binding: tuple
    done: threading.Event = field(default_factory=threading.Event)
    cancel: threading.Event = field(default_factory=threading.Event)
    client: _Client = field(default_factory=_Client)
    result: object = None
    task: asyncio.Task | None = None
    pending: dict | None = None
    session_mode: str | None = None


def _unreadable_session(exc):
    # Do not retry auth, policy, version or transport errors. Never surface peer text.
    if exc.code == -32002:  # ACP resource_not_found
        return True
    if exc.code in (-32000, -32601):
        return False
    details = exc.data if isinstance(exc.data, dict) else {}
    for text in (str(exc), details.get('details'), details.get('message'), exc.data):
        if isinstance(text, str) and 'session' in text.lower() and any(
                marker in text.lower() for marker in ('not found', 'no such', 'failed to read', 'cannot read',
                                                     'could not read', 'read error', 'corrupt', 'unreadable',
                                                     'error reading', 'does not exist', 'failed to load session')):
            return True
    return False


async def _open_session(conn, attempt, plan, workspace):
    from acp.exceptions import RequestError
    params = dict(cwd=str(workspace), mcp_servers=[])
    if 'fork_session_id' in plan:
        parent = plan['fork_session_id']
        try:
            reply = await conn.fork_session(session_id=parent, **params)
            sid = reply.session_id
        except Exception as exc:
            # Only an automatic revision may recover from an unreadable checkpoint.
            if (plan['action'] != 'teammate_request_changes' or not isinstance(exc, RequestError)
                    or not _unreadable_session(exc) or attempt.client.violation or attempt.cancel.is_set()):
                raise Refused('invalid_fork: AGY could not fork the requested session') from exc
        else:
            if not isinstance(sid, str) or not sid.strip() or not sid.isprintable() or sid.strip() == parent.strip():
                raise Refused('invalid_fork: expected a distinct child session')
            attempt.session_mode = 'forked'
            return reply, sid
    attempt.session_mode = 'fresh'
    reply = await conn.new_session(**params)
    return reply, reply.session_id


class AcpLifecycle:
    """Trusted host injection only. One owned stream pair and fresh workspace per attempt."""
    provider = 'agy-acp'
    kind = 'teammates.acp.v1'

    def __init__(self, streams=None, workspace='.', credit_state=None, *, isolated_streams=None, transport=None):
        self.transport = transport
        self.streams = streams
        self.isolated_streams = isolated_streams
        self.workspace = Path(workspace)
        self.credit_state = credit_state
        self._runs = {}
        self._lock = threading.Lock()

    @property
    def binding(self):
        return self.workspace, self.streams, self.isolated_streams, self.credit_state, self.transport

    def supports_role(self, role):
        if role['route'] != 'agy-acp' or not role['reasoning_effort']:
            return False
        if role.get('web_research'):
            from .web_guard import available
            if role['access'] != 'web_only' or not available():
                return False
        if self.transport is not None:
            return role['access'] in ('read_only', 'scoped_write', 'web_only')
        if role['access'] == 'read_only':
            return callable(self.streams) or callable(self.isolated_streams)
        return role['access'] in ('web_only', 'scoped_write') and callable(self.isolated_streams)

    def supports(self, plan):
        if not self.supports_role(plan):
            return False
        if plan.get('web_research'):
            return (plan['web_research'] is True and plan['access'] == 'web_only'
                    and plan['tools'] == ['search_web'] and bool(plan.get('public_brief'))
                    and bool(plan.get('instructions')) and not plan.get('preview_root')
                    and not plan['source_snapshot'] and not plan['writable_paths'] and not plan.get('read_paths')
                    and not plan.keys() & {'source_root', 'edit_plan', 'context', 'source_run_ids', 'follow_up'})
        if plan['access'] == 'scoped_write':
            tools = ['view_file', 'replace_file_content']
            if any(item.get('absent') for item in plan['source_snapshot'].values()):
                tools.append('write_to_file')
            return (plan['tools'] == tools and bool(plan['writable_paths'])
                    and set(plan['writable_paths']).issubset(plan['source_snapshot']))
        if plan['access'] == 'read_only' and plan.get('read_paths'):
            return (plan['tools'] == ['view_file'] and not plan['writable_paths']
                    and set(plan['source_snapshot']) == set(plan['read_paths'])
                    and (self.transport is not None or callable(self.isolated_streams)))
        if plan['tools'] or plan['writable_paths'] or plan['source_snapshot'] or plan.get('read_paths'):
            return False
        if plan['access'] == 'read_only':
            return self.transport is not None or callable(self.streams)
        return bool(plan.get('public_brief'))

    def launch(self, plan, run_id, *, owner, claim, binding=None, defer=False):
        if binding is None:
            binding = self.binding
        if binding != self.binding or not self.supports(plan):
            raise Refused('No isolated transport for this access policy')
        handle = AcpHandle('acp_' + uuid4().hex, run_id, owner, plan['board'], plan['kanban_task'],
                           claim, plan['model'], plan['reasoning_effort'], self.provider, self.kind)
        attempt = _Attempt(handle, binding, pending=plan)
        with self._lock:
            if run_id in self._runs:
                raise Refused('Attempt already used')
            self._runs[run_id] = attempt
        if not defer:
            self.start(handle)
        return handle

    def start(self, handle):
        attempt = self._lookup(handle)
        with self._lock:
            if attempt is None or attempt.pending is None or attempt.cancel.is_set():
                raise Refused('Stale or cancelled attempt')
            plan, attempt.pending = attempt.pending, None
        context = contextvars.copy_context()
        threading.Thread(target=context.run, args=(self._run, attempt, plan), daemon=True,
                         name=handle.run_id).start()

    @staticmethod
    def _preflight(stage, credit_state):
        configured, effective = credit_state()
        if not all(isinstance(c, dict) and c.get('useG1Credits') is False for c in (configured, effective)):
            raise Refused('Explicit disabled credit setting not verified')
        stage.verify()

    async def _turn(self, attempt, plan):
        transport = attempt.binding[-1]
        if transport is None:
            return await self._exchange(attempt, plan, None)
        with transport.attempt(plan['access'], plan['tools']) as guard:
            return await self._exchange(attempt, plan, guard)

    async def _prompt(self, conn, attempt, stage, credit_state, options, brief, writer_role):
        import acp
        client = attempt.client
        sid = client.session
        self._preflight(stage, credit_state)
        if client.violation:
            raise client.refusal()
        if attempt.cancel.is_set():
            raise Refused('Pre-prompt guard refused turn')
        # Arm before sending: an in-memory peer can reply before the outgoing observer runs.
        client.arm(options)
        try:
            reply = await conn.prompt(prompt=[acp.text_block(json.dumps(brief))], session_id=sid)
        except asyncio.CancelledError:
            await asyncio.wait_for(conn.cancel(session_id=sid), timeout=1)
            raise
        finally:
            client.active = False
        if client.request_id is None or client.response_id != client.request_id:
            raise Refused('Unmatched ACP result')
        if reply.usage is not None and _counts(reply.usage) != client.usage.final:
            raise Refused('Invalid final usage')
        if reply.stop_reason != 'end_turn':
            reason = reply.stop_reason
            known = ('max_tokens', 'max_turn_requests', 'refusal', 'cancelled')
            client.fail('guard:stop_reason:' + (reason if reason in known else 'other'))
        if client.violation:
            raise client.refusal()
        if not writer_role and not ''.join(client.text).strip():
            raise Refused('No verified text-only result')

    async def _exchange(self, attempt, plan, guard):
        import acp

        from .acp_scope import EditGuard, GuardError, Workspace
        client = attempt.client
        public = plan['access'] in ('web_only', 'public_only')
        writer_role = plan['access'] == 'scoped_write'
        parent, text_streams, isolated_streams, credit_state, _ = attempt.binding
        if guard:
            parent, credit_state = guard.parent, guard.credit_state
        stage = Workspace(parent, plan)
        research = plan.get('web_research') is True
        if research:
            from .web_guard import WebGuard
            client.guard = WebGuard(attempt.cancel, guard.job.abort if guard else None)
            client.on_violation = client.guard.stop
        elif plan['tools']:
            client.guard = EditGuard(stage, attempt.cancel)
        workspace = stage.path
        if guard:
            guard.verify()
            stage.verify()
            streams = guard.open(workspace)
        else:
            self._preflight(stage, credit_state)
            streams = isolated_streams(workspace, plan['access']) if public or plan['tools'] else text_streams()
        async with streams as (writer, reader):
            async with acp.connect_to_agent(client, writer, reader, observers=[client.observe]) as conn:
                init = await conn.initialize(protocol_version=acp.PROTOCOL_VERSION)
                if init.protocol_version != acp.PROTOCOL_VERSION:
                    raise Refused('ACP protocol mismatch')
                with guard.startup() if guard else nullcontext():
                    session, sid = await _open_session(conn, attempt, plan, workspace)
                    if guard:
                        self._preflight(stage, credit_state)
                client.session = sid
                if not sid or not sid.strip():
                    raise Refused('Missing ACP session')
                options = _options(session)
                original = {k: v.current_value for k, v in options.items()}
                targets = {'model': plan['model'], 'thought_level': plan['reasoning_effort']}
                changing = False
                try:
                    for key, value in targets.items():
                        if _choices(options[key]).count(value) != 1:
                            raise Refused('Unknown or ambiguous ACP selection')
                        changing = True
                        options = await _select(conn, sid, options, key, value)
                    if any(options[k].current_value != v for k, v in targets.items()):
                        raise Refused('Final ACP readback mismatch')
                    if research:
                        brief = {k: plan[k] for k in ('goal', 'public_brief', 'instructions')}
                    elif public:
                        brief = dict(goal=plan['goal'], instructions=plan['public_brief'])
                    else:
                        brief = {k: plan[k] for k in ('goal', 'instructions', 'feedback', 'acceptance_check')}
                        if 'context' in plan:
                            brief['context'] = plan['context']
                    if attempt.session_mode == 'forked':
                        brief['session_note'] = ("Session continued in a fresh staged workspace; ignore earlier temp "
                                                 "paths and use ONLY this turn's staged_paths verbatim.")
                        brief['changed_since_parent'] = plan['changed_since_parent']
                    if plan['tools'] and not public:
                        if 'edit_plan' in plan:
                            brief['edit_plan'] = plan['edit_plan']
                        else:
                            from .acp_outline import navigation
                            changed = plan['changed_since_parent'] if attempt.session_mode == 'forked' else None
                            brief.update(navigation(stage.expected, changed))
                            brief.update(read_paths=plan['read_paths'], writable_paths=plan['writable_paths'])
                            brief['scope_note'] = (
                                'Use ONLY the exact absolute paths in staged_paths verbatim. Use read_file only '
                                'on existing files; edit only files listed in writable_paths. Never pass relative '
                                'paths, original repository paths or unstaged files: any out-of-scope path aborts the turn.')
                            if writer_role:
                                brief['new_paths'] = [n for n, info in plan['source_snapshot'].items()
                                                      if info.get('absent')]
                        # AGY file tools require absolute paths; session/new does not
                        # guarantee that the model sees cwd. Keep the grant relative.
                        brief['staged_paths'] = {name: (workspace / name).as_posix()
                                                 for name in plan['source_snapshot']}
                    await self._prompt(conn, attempt, stage, credit_state, options, brief, writer_role)
                    if research:
                        client.usage.require_final()
                        evidence = await client.guard.read(''.join(client.text))
                        client.usage = _Usage(previous=client.usage.final)
                        client.request_id = client.response_id = None
                        client.text.clear()
                        await self._prompt(conn, attempt, stage, credit_state, options, evidence, False)
                        client.usage.require_final()
                        client.guard.verify(''.join(client.text))
                finally:
                    # The remote may have switched even when the readback was bad.
                    if changing:
                        await _restore_selection(conn, sid, options, original)
        # Do the final inventory only after the transport has closed its worker.
        if client.violation:
            raise client.refusal()
        if writer_role:
            from .review_artifacts import publish
            try:
                evidence = client.guard.result(client.usage.receipt())
            except GuardError as exc:
                client.fail(exc=exc)
                raise client.refusal() from exc
            client.text = [publish(attempt.handle, stage, evidence, attempt.cancel)]
        else:
            if not research and client.guard and (client.guard.phase != 'idle' or not client.guard.reads):
                client.fail('guard:no_completed_read')
                raise client.refusal()
            try:
                stage.verify()
            except (ValueError, OSError, RuntimeError) as exc:
                client.fail('guard:disk_mismatch')
                raise client.refusal() from exc

    def _run(self, attempt, plan):
        async def bounded():
            with self._lock:
                if attempt.cancel.is_set():
                    return
                attempt.task = asyncio.create_task(self._turn(attempt, plan))
            try:
                await asyncio.wait_for(attempt.task, plan['time_limit_seconds'])
            finally:
                with self._lock:
                    attempt.task = None
        failure = None
        try:
            asyncio.run(bounded())
        except asyncio.CancelledError:
            failure = 'Turn cancelled'
        except Refused as exc:
            failure = str(exc)
        except Exception as exc:
            failure = ('ACP failed: ' if self.provider == 'agy-acp' else 'Review failed: ') + type(exc).__name__
        if failure and attempt.client.violation_reason:
            failure = str(attempt.client.refusal())
        state = 'CANCELLED' if attempt.cancel.is_set() else 'FAILED' if failure else 'SUCCEEDED'
        text = ''.join(attempt.client.text) if state == 'SUCCEEDED' else ''
        attempt.result = SimpleNamespace(handle=attempt.handle, terminal_state=state, ready=True,
            summary=text, result_hash=hashlib.sha256(text.encode()).hexdigest() if text else None,
            error_message=failure, completed_at=time.time(), usage_metadata=attempt.client.usage.receipt(),
            session_mode=attempt.session_mode,
            acp_session_id=attempt.client.session if state == 'SUCCEEDED' and self.provider == 'agy-acp' else None)
        # The durable bundle and ledger own the handoff, not the in-memory edit guard.
        attempt.client.guard = attempt.client.on_violation = None
        attempt.done.set()

    def _lookup(self, handle):
        with self._lock:
            found = self._runs.get(handle.run_id)
            return found if found and found.handle == handle else None

    def status(self, handle):
        item = self._lookup(handle)
        state = 'UNKNOWN' if not item else item.result.terminal_state if item.done.is_set() else 'RUNNING'
        return SimpleNamespace(state=state)

    def wait(self, handle, *, timeout_seconds):
        item = self._lookup(handle)
        expired = item is not None and not item.done.wait(timeout=max(timeout_seconds, 0))
        return SimpleNamespace(state=self.status(handle).state, timed_out=expired)

    def result(self, handle):
        item = self._lookup(handle)
        return item.result if item and item.done.is_set() else SimpleNamespace(ready=False)

    def cancel(self, handle, *, reason):
        item = self._lookup(handle)
        with self._lock:
            accepted = item is not None and not item.done.is_set() and not item.cancel.is_set()
            if accepted:
                item.cancel.set()
                if item.task is not None:
                    item.task.get_loop().call_soon_threadsafe(item.task.cancel)
        return SimpleNamespace(accepted=accepted, state=self.status(handle).state)
