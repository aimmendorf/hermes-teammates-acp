"""Offline Windows isolation decisions with synthetic worker and oplock observations."""
import json
import sys
from contextlib import contextmanager
from types import SimpleNamespace as NS

import pytest

import test_acp_lane
from hermes_teammates import win_transport as wt

lane = test_acp_lane.lane

PREFIX = "Could not verify AGY worker, settings or tool isolation"
PRIVATE = "private-sentinel"


@contextmanager
def refused(caplog, code):
    caplog.clear()
    with pytest.raises(wt.Refused) as exc:
        yield
    assert str(exc.value) == PREFIX + (f" [{code}]" if code else "")
    record, = [r for r in caplog.records if r.name == wt.__name__]
    assert record.levelname == "WARNING" and not record.exc_info
    assert PRIVATE not in caplog.text
    fields = json.loads(record.getMessage())
    assert fields.pop("code") == (code or "iso:unknown")
    for value in fields.values():
        assert type(value) in (int, float, bool) or (
            isinstance(value, list) and all(type(x) is int for x in value)
        )


@pytest.fixture
def guard(tmp_path, monkeypatch):
    root = tmp_path / PRIVATE
    root.mkdir()
    config = root / "settings.json"
    config.write_text(json.dumps({"useG1Credits": False, "theme": PRIVATE}))
    transport = wt.WindowsTransport(root / "agy.exe", config, (("SystemRoot", PRIVATE),))
    g = wt.Guard(transport, root, "read_only", [])
    g.cfg = wt.settings(config)
    g.cmd(g.parent)
    g.start, g.start_mono, g.verified_read = 100.0, 10.0, None
    g.wconfig = NS(read=100.1, read_mono=10.1, verify=lambda: None)
    g.wprofile = NS(read=100.2, read_mono=10.2, verify=lambda: None)
    g.argv = ["--worker", "--sandbox", "--include-default-customizations=false", "--agent=teammate",
              "--gemini_dir=.gemini", "--app_data_dir=antigravity-cli"]
    g.diag = ("worker=true Booting backend (overlay=false) Advertising available models to client: "
              f"Creating CLI server backend: {PRIVATE} appDataDir={root} languageServer=ok")
    g.worker = NS(pid=12, create_time=lambda: 100.01, environ=dict)
    g.job = NS(has=lambda pid: pid in (11, 12))
    monkeypatch.setattr(g, "details", lambda: (g.worker, g.argv, g.diag))
    return g


@pytest.mark.parametrize("created", [99.985, 99.95, 100.115, 100.1 + 0.05])
def test_quantized_creation_allowed(guard, created):
    guard.worker.create_time = lambda: created
    assert guard.effective()["useG1Credits"] is False
    assert guard.verified_read == guard.wconfig.read


@pytest.mark.parametrize("created,config,profile", [
    (98, 10.1, 10.2), (99.949, 10.1, 10.2), (100.151, 10.1, 10.2),
    (100, 9.999, 10.2), (100, 10.1, 10.099), (100, None, 10.2),
])
def test_timestamp_order(guard, caplog, created, config, profile):
    guard.worker.create_time = lambda: created
    guard.wconfig.read_mono, guard.wprofile.read_mono = config, profile
    with refused(caplog, "iso:timestamp_order"):
        guard.effective()
    assert guard.verified_read is None
    if config is not None:
        fields = json.loads(caplog.records[-1].getMessage())
        assert fields["monotonic"] is True
        assert fields["start_to_worker_ms"] == pytest.approx((created - guard.start) * 1000)
        assert fields["config_to_profile_ms"] == pytest.approx((profile - config) * 1000)


def test_profile_wall_clock_jump_and_monotonic_ties(guard):
    guard.wprofile.read = 90
    guard.wprofile.read_mono = guard.wconfig.read_mono = guard.start_mono
    guard.effective()


def test_legacy_watches_use_wall_order(guard, caplog):
    del guard.wconfig.read_mono, guard.wprofile.read_mono
    guard.effective()
    guard.wprofile.read = guard.wconfig.read - 0.001
    with refused(caplog, "iso:timestamp_order"):
        guard.effective()


@pytest.mark.parametrize("name", ["wconfig", "wprofile"])
def test_missing_read(guard, caplog, name):
    def fail():
        raise ValueError(PRIVATE)

    watch = getattr(guard, name)
    watch.read = None
    watch.info, watch.error = (1, 24, 5, 1, 3, 6, 0), 995
    watch.verify = fail
    with refused(caplog, f"iso:{name}_no_read"):
        guard.effective()
    fields = json.loads(caplog.records[-1].getMessage())
    assert fields["info"] == list(watch.info) and fields["error"] == watch.error
    assert guard.verified_read is None


def test_watch_uses_both_clocks(guard, monkeypatch):
    monkeypatch.setattr(wt, "time", NS(time=lambda: 110, monotonic=lambda: 11))
    guard.wconfig.start = guard.wprofile.start = lambda: None
    guard.watch()
    assert (guard.start, guard.start_mono) == (110, 11)


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 oplock")
def test_ack_records_monotonic_sample(tmp_path):
    import time
    from hermes_teammates.win_job import Watch

    path = tmp_path / "watched"
    path.touch()
    with Watch(path) as watch:
        start = time.monotonic()
        watch.start()
        path.read_bytes()
        watch.thread.join(2)
        watch.verify()
        assert start <= watch.read_mono <= time.monotonic()


@pytest.mark.parametrize("code", [None, PRIVATE, "iso:" + PRIVATE])
def test_no_arbitrary_diagnostic_text(caplog, code):
    with refused(caplog, None):
        wt.require(False, code, info=(PRIVATE,), error=PRIVATE, **{PRIVATE: 1})


@pytest.mark.parametrize("data,code", [
    (None, "iso:settings_path"),
    ('{"broken":', "iso:settings_json"),
    ('{"useG1Credits":false,"useg1credits":false}', "iso:settings_duplicate"),
    ('{"useG1Credits":0}', "iso:settings_credits"),
    ('{"useG1Credits":false,"allowNonWorkspaceAccess":true}', "iso:settings_workspace"),
    ('{"useG1Credits":false,"toolPermission":"always-allow"}', "iso:settings_tool_permission"),
    ('{"useG1Credits":false,"permissions":{"allow":["private-sentinel"]}}', "iso:settings_perms"),
])
def test_settings_refusal(tmp_path, caplog, data, code):
    path = tmp_path / PRIVATE
    if data is not None:
        path.write_text(data)
    with refused(caplog, code):
        wt.settings(path)


@pytest.mark.parametrize("access", ["scoped_write", "web_only", "read_only"])
def test_invalid_tools(guard, tmp_path, caplog, access):
    with refused(caplog, "iso:tools_allowlist"):
        wt.Guard(guard, tmp_path / "tools", access, [PRIVATE])


@pytest.mark.parametrize("code", [
    "iso:wconfig_repeat", "iso:settings_changed", "iso:profile_changed", "iso:worker_argv",
    "iso:worker_forbidden_arg", "iso:worker_env", "iso:diag_markers", "iso:diag_appdir",
    "iso:diag_settings_err", "iso:worker_config_path", "iso:launch_credits", "iso:credit_mismatch",
])
def test_effective_refusal(guard, caplog, code):
    if code == "iso:wconfig_repeat":
        guard.effective()
        guard.wconfig.read += 0.001
    elif code == "iso:settings_changed":
        guard.config.write_bytes(guard.cfg + b" ")
    elif code == "iso:profile_changed":
        guard.profile.write_text(PRIVATE)
    elif code == "iso:worker_argv":
        guard.argv.append("--agent=" + PRIVATE)
    elif code == "iso:worker_forbidden_arg":
        guard.argv.append("--settings=" + PRIVATE)
    elif code == "iso:worker_env":
        guard.worker.environ = lambda: {"CREDIT_" + PRIVATE: PRIVATE}
    elif code == "iso:diag_markers":
        guard.diag = guard.diag.replace("worker=true", PRIVATE)
    elif code == "iso:diag_appdir":
        guard.diag += "\n" + guard.diag
    elif code == "iso:diag_settings_err":
        guard.diag += "\nerror loading settings: " + PRIVATE
    elif code == "iso:worker_config_path":
        guard.diag = guard.diag.replace("appDataDir=", "appDataDir=" + PRIVATE)
    elif code == "iso:launch_credits":
        guard.args[2] = json.dumps({"useG1Credits": True, "other": PRIVATE})
    elif code == "iso:credit_mismatch":
        guard.verify = lambda: {"useG1Credits": False}
    with refused(caplog, code):
        guard.credit_state()
    if code == "iso:diag_markers":
        assert json.loads(caplog.records[-1].getMessage()) == {
            "code": code, "worker": False, "backend": True, "models": True,
        }


@pytest.mark.parametrize("code", ["iso:worker_job", "iso:worker_count", "iso:worker_exe", "iso:diag_read"])
def test_process_checks(guard, caplog, monkeypatch, code):
    guard.process = NS(pid=11, children=lambda recursive: [guard.worker])
    guard.worker.name = lambda: "agy.exe"
    guard.worker.cmdline = lambda: guard.argv
    guard.config.with_name("agy.exe").touch()
    guard.worker.exe = lambda: str(guard.config) if code == "iso:worker_exe" else guard.exe
    monkeypatch.setitem(sys.modules, "psutil", NS(Process=lambda pid: guard.process))
    if code == "iso:worker_count":
        guard.process.children = lambda recursive: [guard.worker, guard.worker]
    if code == "iso:worker_job":
        guard.job.has = lambda pid: pid != guard.worker.pid
    with refused(caplog, code):
        wt.Guard.details(guard)


@pytest.mark.parametrize("code", ["iso:version", "iso:worker_job", "iso:exit_clean"])
def test_open_refusals(guard, caplog, code):
    import asyncio
    from contextlib import asynccontextmanager

    async def readline():
        return PRIVATE.encode() if code == "iso:version" else b"1.6.1"

    @asynccontextmanager
    async def child(*_):
        yield NS(pid=11, stdin=None, stdout=NS(readline=readline), returncode=0)

    async def run():
        async with guard.open(guard.parent):
            assert code == "iso:exit_clean"

    guard.job = NS(child=child, has=lambda pid: code != "iso:worker_job", count=lambda: 1)
    with refused(caplog, code):
        asyncio.run(run())


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 named mutex")
def test_unverified_startup(guard, caplog, monkeypatch):
    from contextlib import nullcontext
    from hermes_teammates import win_job

    monkeypatch.setattr(win_job, "Watch", lambda *a, **kw: nullcontext(guard.wconfig))
    monkeypatch.setattr(guard, "watch", lambda: None)
    with refused(caplog, "iso:startup_unverified"), guard.startup():
        pass


@pytest.mark.skipif(sys.platform != "win32", reason="Windows CLI discovery")
@pytest.mark.parametrize("code", ["iso:platform", "iso:worker_exe"])
def test_discovery_fails_closed(monkeypatch, tmp_path, caplog, code):
    from hermes_teammates import win_job

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / PRIVATE))
    if code == "iso:platform":
        monkeypatch.setattr(win_job, "P", win_job.D)
    assert wt.discover() is None
    assert PRIVATE not in caplog.text
    assert json.loads(caplog.records[-1].getMessage()) == {"code": code}


def test_refusal_reaches_ledger_before_prompt(lane, guard):
    guard.argv.append("--settings=" + PRIVATE)
    lane.rig.host.acp.credit_state = guard.credit_state
    run = lane.launch()
    result = lane.wait(run)
    assert result["kanban_outcome"] == "blocked" and not lane.peer.calls("session/prompt")
    with lane.rig.store() as store:
        assert store.get(run, "owner")["error"] == PREFIX + " [iso:worker_forbidden_arg]"


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 oplock")
@pytest.mark.parametrize("status,expected", [(258, 258), (0xFFFFFFFF, 6), (0, 6)])
def test_failed_ack_retains_status_without_confirming_read(tmp_path, monkeypatch, status, expected):
    from hermes_teammates import win_job as job

    watch = job.Watch(tmp_path)
    watch.ev = watch.h = watch.ov = None
    watch.size = job.D()
    monkeypatch.setattr(job, "wait", lambda *_: status)
    monkeypatch.setattr(job, "result", lambda *_: False)
    monkeypatch.setattr(job.c, "get_last_error", lambda: 6)
    watch._ack()
    assert watch.error == expected and watch.read is None and watch.read_mono is None
    with pytest.raises(ValueError):
        watch.verify()
