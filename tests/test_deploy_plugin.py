"""Local-only CLI tests: no real gateway, executable, git checkout or Hermes home."""
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('deploy_plugin', ROOT / 'scripts/deploy_plugin.py')
deploy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(deploy)


def snapshot(root):
    return {p.relative_to(root): p.read_bytes() if p.is_file() else None for p in root.rglob('*')}


@pytest.fixture
def site(tmp_path, monkeypatch):
    src, home = tmp_path / 'src', tmp_path / 'home'
    dst = home / 'plugins' / 'hermes-teammates'
    src.mkdir()
    dst.mkdir(parents=True)
    for name in ('plugin.yaml', 'teammates_config.py'):
        (src / name).write_bytes((ROOT / name).read_bytes())
    (src / 'worker.py').write_bytes(b'# new\n')
    (dst / 'worker.py').write_bytes(b'# old\n')
    (dst / '.git').mkdir()
    (dst / '.git/HEAD').write_bytes(b'preserve')
    for name in ('.env', 'private.key', 'secret.yaml', 'changes.diff', '.codegraph/data', '__pycache__/a.pyc'):
        path = src / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b'excluded')
    staged = tmp_path / 'stage.yaml'
    staged.write_bytes(b'teammates:\r\n  reviewer: {}\r\n')
    roster = home / 'teammates.yaml'
    roster.write_bytes(b'teammates: {}\n')
    calls = []
    clock = SimpleNamespace(now=1700000000, elapsed=0)

    def sleep(seconds):
        clock.elapsed += seconds

    clock.time = lambda: clock.now + clock.elapsed
    clock.monotonic = lambda: clock.elapsed
    clock.sleep = sleep
    monkeypatch.setattr(deploy, 'time', clock)
    monkeypatch.setattr(deploy, 'alive', lambda pid: pid in (101, 202) and pid == clock.pid)
    monkeypatch.setenv('HERMES_HOME', str(home))

    def state(pid=101, **fields):
        clock.pid = pid
        record = dict(pid=pid, updated_at=clock.time(), active_agents=0, active_work=None, status='running')
        record.update(fields)
        (home / 'gateway_state.json').write_text(json.dumps(record))
        (home / 'gateway.pid').write_text(json.dumps({'pid': pid} if pid == 101 else pid))

    state()

    def restart(command, *, env, stdin):
        assert stdin == deploy.subprocess.DEVNULL
        calls.append(command)
        assert env['HERMES_HOME'] == str(home)
        assert roster.read_bytes() == b'teammates: {}\n'
        assert not list((home / 'backups').glob('teammates-before-*'))
        assert (dst / 'worker.py').read_bytes() == b'# new\n'
        state(202, updated_at=datetime.fromtimestamp(clock.time(), timezone.utc).isoformat())
        return SimpleNamespace(returncode=0)

    def invoke(*flags, run=restart, with_roster=True):
        args = ['--src', str(src), '--hermes-exe', 'fake-hermes', *flags]
        if with_roster:
            args.extend(['--roster-src', str(staged)])
        return deploy.main(args, run=run)

    return SimpleNamespace(**locals())


@pytest.mark.parametrize('fields', [{'active_agents': 1}, {'active_work': ['task']}])
def test_busy_before_writes(site, fields):
    site.state(**fields)
    before = snapshot(site.tmp_path)
    assert site.invoke() == 1
    assert snapshot(site.tmp_path) == before and not site.calls


def test_preflight_visible_before_gateway_wait(site, monkeypatch):
    from contextlib import redirect_stdout
    from io import BytesIO, TextIOWrapper

    buffer = BytesIO()

    def wait(home, args):
        plan = buffer.getvalue().decode()
        assert str(site.dst / 'worker.py') in plan and 'fake-hermes' in plan
        assert f'install {site.staged} -> {site.roster} SHA256' in plan
        raise RuntimeError('gateway wait reached')

    monkeypatch.setattr(deploy, 'wait_gateway', wait)
    with TextIOWrapper(buffer, encoding='utf-8') as out, redirect_stdout(out):
        with pytest.raises(RuntimeError, match='gateway wait reached'):
            site.invoke('--wait-idle', '5')


def test_wait_clears(site):
    site.state(active_agents=2)
    def clear(seconds):
        site.clock.elapsed += seconds
        site.state()
    site.clock.sleep = clear
    assert site.invoke('--wait-idle', '5') == 0
    assert site.clock.elapsed == 3
    assert site.calls == [['fake-hermes', 'gateway', 'restart']]


def test_explicit_force(site):
    site.state(active_work=['busy'])
    assert site.invoke('--yes', with_roster=False) == 0
    assert site.calls == [['fake-hermes', 'gateway', 'restart', '--yes']]
    assert site.roster.read_bytes() == b'teammates: {}\n'


@pytest.mark.parametrize('fields', [{'updated_at': 1699999879}, {'pid': 303}, {'active_agents': False},
                                    {'active_work': {}}, {'status': 'failed'}])
def test_bad_state_even_with_force(site, fields):
    site.state(**fields)
    before = snapshot(site.tmp_path)
    assert site.invoke('--yes') == 1
    assert snapshot(site.tmp_path) == before and not site.calls


@pytest.mark.parametrize('raw', ['teammates: []', 'teammates: {}\nlane: bad', 'teammates: {bad: {oops: true}}',
                                'teammates: {}\nteammates: {}', 'teammates: ['])
def test_invalid_config(site, raw):
    site.staged.write_text(raw)
    before = snapshot(site.tmp_path)
    assert site.invoke() == 1
    assert snapshot(site.tmp_path) == before and not site.calls


def test_dry_run(site, capsys):
    before = snapshot(site.tmp_path)
    assert site.invoke('--dry-run') == 0
    plan = capsys.readouterr().out
    assert str(site.dst / 'worker.py') in plan and str(site.roster) in plan
    assert 'fake-hermes' in plan and 'SHA256' in plan and 'changes.diff' not in plan
    assert snapshot(site.tmp_path) == before and not site.calls


def test_old_gateway_still_alive(site, monkeypatch):
    monkeypatch.setattr(deploy, 'alive', lambda pid: True)
    assert site.invoke() == 1
    assert site.roster.read_bytes() == b'teammates: {}\n'


def test_state_without_pid_file(site):
    (site.home / 'gateway.pid').unlink()
    assert site.invoke() == 0


def test_pid_file_alone_cannot_identify_running_state(site):
    def incomplete(*args, **kwargs):
        result = site.restart(*args, **kwargs)
        path = site.home / 'gateway_state.json'
        state = json.loads(path.read_bytes())
        del state['pid']
        path.write_text(json.dumps(state))
        return result

    assert site.invoke(run=incomplete) == 1
    assert site.roster.read_bytes() == b'teammates: {}\n'


@pytest.mark.skipif(deploy.os.name != 'nt', reason='Windows process API')
def test_access_denied_is_not_a_retired_pid(monkeypatch):
    import ctypes
    from unittest.mock import Mock

    kernel = Mock()
    kernel.OpenProcess.return_value = None
    monkeypatch.setattr(ctypes, 'WinDLL', lambda *args, **kwargs: kernel)
    monkeypatch.setattr(ctypes, 'get_last_error', lambda: 5)
    with pytest.raises(OSError):
        deploy.alive(101)


def test_normalized_cli_path(site):
    assert deploy.checked(site.home / '..' / 'stage.yaml') == site.staged.resolve()


def test_host_yaml_semantics(site):
    site.staged.write_bytes(b'teammates: {reviewer: {description: yes}}')
    assert site.invoke('--dry-run') == 0
    site.staged.write_bytes('teammates: {}'.encode('utf-16'))
    assert site.invoke('--dry-run') == 1


def test_no_git_target(site):
    before = snapshot(site.tmp_path)
    assert site.invoke('--dst', str(site.dst / '.git')) == 1
    assert snapshot(site.tmp_path) == before


def test_nonzero_even_if_pid_changed(site):
    def race(*args, **kwargs):
        site.restart(*args, **kwargs)
        return SimpleNamespace(returncode=7)
    assert site.invoke(run=race) == 1
    assert site.clock.elapsed == 0
    assert site.roster.read_bytes() == b'teammates: {}\n'
    assert not list((site.home / 'backups').glob('teammates-before-*'))


@pytest.mark.parametrize('pid,status', [(101, 'running'), (202, 'starting'), (303, 'running')])
def test_restart_not_confirmed(site, pid, status):
    def stuck(*args, **kwargs):
        site.state(pid, status=status)
        return SimpleNamespace(returncode=0)
    assert site.invoke(run=stuck) == 1
    assert site.clock.elapsed == deploy.RESTART_TIMEOUT
    assert site.roster.read_bytes() == b'teammates: {}\n'
    assert not list((site.home / 'backups').glob('teammates-before-*'))


def test_no_restart_guard(site):
    before = snapshot(site.tmp_path)
    assert site.invoke('--no-restart', '--yes') == 1
    assert snapshot(site.tmp_path) == before
    assert site.invoke('--no-restart', '--allow-roster-without-restart') == 0
    assert site.roster.read_bytes() == site.staged.read_bytes() and not site.calls


def test_aliases(site):
    before = snapshot(site.tmp_path)
    for flag, path in [('--dst', site.src), ('--roster-dst', site.staged), ('--backup-dir', site.dst)]:
        assert site.invoke(flag, str(path)) == 1
    assert snapshot(site.tmp_path) == before and not site.calls


def test_symlink_escape(site):
    try:
        (site.dst / 'plugin.yaml').symlink_to(site.staged)
    except OSError:
        pytest.skip('symlink privileges unavailable')
    before = snapshot(site.tmp_path)
    assert site.invoke() == 1
    assert snapshot(site.tmp_path) == before and not site.calls


def test_happy_path(site, capsys):
    validated = site.staged.read_bytes()
    def restart(*args, **kwargs):
        site.staged.write_bytes(b'changed after validation')
        return site.restart(*args, **kwargs)
    assert site.invoke(run=restart) == 0
    assert '101 -> 202' in capsys.readouterr().out
    assert site.calls == [['fake-hermes', 'gateway', 'restart']]
    archive, = (site.home / 'backups').glob('hermes-teammates-deploy-*')
    saved, = (site.home / 'backups').glob('teammates-before-deploy-*.yaml')
    assert snapshot(archive) == {Path('worker.py'): b'# old\n'}
    assert saved.read_bytes() == b'teammates: {}\n'
    assert site.roster.read_bytes() == validated
    assert (site.dst / '.git/HEAD').read_bytes() == b'preserve'
    expected = {'worker.py', 'plugin.yaml', 'teammates_config.py'}
    assert {p.name for p in site.dst.iterdir()} == expected | {'.git'}
    for name in expected:
        assert hashlib.sha256((site.src / name).read_bytes()).digest() == hashlib.sha256((site.dst / name).read_bytes()).digest()
