"""AGY workdir deletion must not decide the outcome of a turn."""
from contextlib import nullcontext
import shutil
import sys
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize('failure', ['transient', 'persistent', 'inner'])
def test_workdir_cleanup(tmp_path, monkeypatch, caplog, failure):
    from hermes_teammates import win_transport as transport

    released = []

    class Job(nullcontext):
        def __exit__(self, *exc):
            released.append('job')

    job = SimpleNamespace(Job=Job, Watch=lambda path: nullcontext())
    monkeypatch.setitem(sys.modules, transport.__package__ + '.win_job', job)
    monkeypatch.setattr(transport, 'data_dir', lambda _: tmp_path)
    monkeypatch.setattr(transport, 'settings', lambda _: b'{}')
    monkeypatch.setattr(transport, 'Guard', lambda _, root, *args: SimpleNamespace(
        root=root, profile=root / 'profile', verify=lambda: None))
    real_remove = shutil.rmtree
    attempts = []
    delays = []

    def remove(path, *args, **kwargs):
        assert released == ['job']
        attempts.append(path)
        if failure == 'transient' and len(attempts) > 1:
            return real_remove(path, *args, **kwargs)
        error = OSError if failure == 'inner' else PermissionError
        raise error('private-log-name')

    runner = transport.WindowsTransport(tmp_path, tmp_path, ())
    expected = pytest.raises(RuntimeError, match='inner failure') if failure == 'inner' else nullcontext()
    with monkeypatch.context() as m:
        m.setattr(shutil, 'rmtree', remove)
        m.setattr(transport.time, 'sleep', delays.append)
        with expected, runner.attempt('read_only', []) as guard:
            assert guard.root.parent == tmp_path and guard.root.is_dir()
            if failure == 'inner':
                raise RuntimeError('inner failure')
    assert 0 < sum(delays) <= 2.1 and len(attempts) == len(delays) + 1
    assert all(str(p) == str(guard.root) for p in attempts)
    if failure == 'transient':
        assert len(attempts) == 2 and not guard.root.exists()
    else:
        assert guard.root.exists() and 'cleanup' in caplog.text and 'private-log-name' not in caplog.text
