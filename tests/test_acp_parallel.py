"""The global AGY watch must not survive into a prompt."""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace

import pytest
import test_acp_lane

lane = test_acp_lane.lane


@pytest.mark.parametrize('fail', [False, True])
def test_watch_released_before_prompt_and_on_error(lane, fail):
    calls = []

    @contextmanager
    def startup():
        calls.append('lock')
        try:
            guard.watch()
            yield
        finally:
            calls.extend(['close', 'unlock'])

    def check():
        calls.append('check')
        if fail:
            raise ValueError('no confirmed read')
        return lane.credits

    def write(data):
        method = json.loads(data).get('method')
        if method in ('session/new', 'session/prompt'):
            calls.append(method)
        original(data)

    original = lane.peer.write
    lane.peer.write = write
    guard = SimpleNamespace(startup=startup, watch=lambda: calls.append('watch'), parent=lane.workspace,
                            verify=lambda: None, credit_state=check, open=lambda path: lane.peer.streams())
    lane.rig.host.acp.transport = SimpleNamespace(attempt=lambda *_: nullcontext(guard))
    result = lane.wait(lane.launch())
    assert calls == ['lock', 'watch', 'session/new', 'check', 'close', 'unlock'] + (
        [] if fail else ['check', 'session/prompt'])
    assert result['kanban_outcome'] == ('blocked' if fail else 'review')


windows = pytest.mark.skipif(sys.platform != 'win32', reason='Win32 named kernel objects')


@windows
def test_mutex_canonical_bounded_and_abandoned(tmp_path):
    from hermes_teammates import win_job as job

    config, other = tmp_path / 'settings.json', tmp_path / 'other.json'
    config.touch()
    other.touch()

    def enter(path):
        with job.startup_mutex(path, timeout_ms=100):
            return True

    with ThreadPoolExecutor(1) as pool:
        with job.startup_mutex(config):
            with pytest.raises(TimeoutError):
                pool.submit(enter, config.with_name('SETTINGS.JSON')).result(2)
            assert pool.submit(enter, other).result(2)
        assert pool.submit(enter, config).result(2)
        # Thread exits owning the mutex. Keep its handle open across thread exit.
        handle = pool.submit(job.create_mutex, None, True, job.mutex_name(config)).result(2)
        assert handle
    try:
        assert enter(config)
        with ThreadPoolExecutor(1) as pool:
            assert pool.submit(enter, config).result(2)
    finally:
        job.close(handle)


@windows
def test_closed_watch_latches_read_but_rechecks_bytes(tmp_path, monkeypatch):
    from hermes_teammates import win_job as job
    from hermes_teammates import win_transport as wt

    monkeypatch.setattr(wt, 'data_dir', lambda _: tmp_path)
    config = tmp_path / 'settings.json'
    config.write_bytes(b'{"useG1Credits": false}')
    transport = wt.WindowsTransport(tmp_path / 'agy.exe', config, (('SystemRoot', 'unused'),))
    with transport.attempt('read_only', []) as guard:
        guard.cmd(guard.parent)
        argv = ['--worker', '--sandbox', '--include-default-customizations=false', '--agent=teammate',
                '--gemini_dir=.gemini', '--app_data_dir=antigravity-cli']
        diag = ('worker=true Booting backend (overlay=false) Advertising available models to client: '
                f'Creating CLI server backend: ok appDataDir={tmp_path} languageServer=ok')
        worker = SimpleNamespace(create_time=lambda: guard.start, environ=dict)
        monkeypatch.setattr(guard, 'details', lambda: (worker, argv, diag))
        with ThreadPoolExecutor(1) as pool, guard.startup():
            # A concurrent prompt re-check is not evidence that this worker read the file.
            other = pool.submit(wt.settings, config)
            with pytest.raises(TimeoutError):
                other.result(0.15)
            assert guard.wconfig.read is None
            config.read_bytes()
            guard.profile.read_bytes()
            guard.credit_state()
            assert other.result(1) == guard.cfg
        assert guard.wconfig.h is None  # no open handle survives verification
        monkeypatch.setattr(job, 'startup_mutex', lambda *_: pytest.fail('boot mutex reacquired'))
        assert guard.credit_state()[0]['useG1Credits'] is False
        config.write_bytes(b'{"useG1Credits":false}')
        with pytest.raises(wt.Refused):
            guard.credit_state()
        config.write_bytes(guard.cfg)
        monkeypatch.setattr(guard, 'definition', b'changed')
        with pytest.raises(wt.Refused):
            guard.credit_state()
