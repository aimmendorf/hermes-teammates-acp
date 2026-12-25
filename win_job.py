"""Windows x64: assign suspended children to a private kill-on-close job before resume.

Handles are not inheritable. A settings observation uses one read/handle oplock;
it is evidence of an open in a bounded interval, not a process identity oracle.
"""

import asyncio
import contextlib
import ctypes as c
import hashlib
import os
import struct
import subprocess
import threading
import time
import psutil
from ctypes import wintypes as w

k = c.WinDLL("kernel32", use_last_error=True)
P, D, H, B = w.LPVOID, w.DWORD, w.HANDLE, w.BOOL


def api(name, result, *args):
    fn = getattr(k, name)
    fn.argtypes = args
    fn.restype = result
    return fn


def ok(x):
    if not x:
        raise c.WinError(c.get_last_error())
    return x


create = api("CreateJobObjectW", H, P, w.LPCWSTR)
setinfo = api("SetInformationJobObject", B, H, D, P, D)
getinfo = api("QueryInformationJobObject", B, H, D, P, D, P)
assign = api("AssignProcessToJobObject", B, H, H)
belongs = api("IsProcessInJob", B, H, H, P)
process = api("OpenProcess", H, D, B, D)
thread = api("OpenThread", H, D, B, D)
resume = api("ResumeThread", D, H)
close = api("CloseHandle", B, H)
kill = api("TerminateJobObject", B, H, D)


class Job:
    def __enter__(self):
        if c.sizeof(P) != 8:
            raise RuntimeError("Requires Windows x64")
        self.job = ok(create(None, None))
        limits = c.create_string_buffer(144)
        D.from_buffer(limits, 16).value = 0x2000
        try:
            # JobObjectExtendedLimitInformation.BasicLimitInformation.LimitFlags
            ok(setinfo(self.job, 9, limits, len(limits)))  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        except BaseException:
            close(self.job)
            raise
        return self

    def __exit__(self, *exc):
        ok(close(self.job))

    def abort(self):
        # The owned process tree only. Do not await another tool update or the turn timeout.
        ok(kill(self.job, 1))

    def count(self):
        info = c.create_string_buffer(48)
        ok(getinfo(self.job, 1, info, len(info), None))
        return D.from_buffer(info, 40).value

    def has(self, pid):
        h = ok(process(0x1000, False, pid))
        status = B()
        try:
            ok(belongs(h, self.job, c.byref(status)))
            return bool(status.value)
        finally:
            close(h)

    @contextlib.asynccontextmanager
    async def child(self, cmd, cwd, env, diag):
        if self.count():
            raise RuntimeError("Job in use")
        creating = asyncio.create_task(
            asyncio.create_subprocess_exec(
                *cmd,
                cwd=cwd,
                env=env,
                stdin=-1,
                stdout=-1,
                stderr=diag,
                creationflags=0x4 | subprocess.CREATE_NO_WINDOW,
                limit=1 << 22,
            )
        )
        try:
            p = await asyncio.shield(creating)
        except asyncio.CancelledError:
            # Never abandon a suspended process during asynchronous creation.
            p = await creating
            if p.returncode is None:
                p.kill()
            p.stdin.close()
            await asyncio.wait_for(p.wait(), 5)
            raise
        started = False
        graceful = False
        try:
            h = ok(process(0x1101, False, p.pid))
            try:
                ok(assign(self.job, h))
            finally:
                close(h)
            if not self.has(p.pid) or self.count() != 1:
                raise RuntimeError("Failed process binding")
            (only,) = psutil.Process(p.pid).threads()
            t = ok(thread(2, False, only.id))
            try:
                if resume(t) != 1:
                    raise RuntimeError("unexpected suspend count")
                started = True
            finally:
                close(t)
            yield p
            graceful = True
        finally:
            if not started and p.returncode is None:
                p.kill()
            p.stdin.close()
            try:
                # Allow slow final log/database flushes only on normal exit.
                if graceful and p.returncode is None:
                    await asyncio.wait_for(p.wait(), 15)
            except asyncio.TimeoutError:
                pass
            finally:
                if self.count():
                    ok(kill(self.job, 1))
                await asyncio.wait_for(p.wait(), 5)
                for _ in range(50):
                    if not self.count():
                        break
                    await asyncio.sleep(0.04)
                if self.count():
                    raise RuntimeError("Orphan in job")


cf = api("CreateFileW", H, w.LPCWSTR, D, D, P, D, D, H)
event = api("CreateEventW", H, P, B, B, w.LPCWSTR)
open_event = api("OpenEventW", H, D, B, w.LPCWSTR)
control = api("DeviceIoControl", B, H, D, P, D, P, D, P, P)
wait = api("WaitForSingleObject", D, H, D)
result = api("GetOverlappedResult", B, H, P, P, B)
cancel = api("CancelIoEx", B, H, P)


create_mutex = api("CreateMutexW", H, P, B, w.LPCWSTR)
release_mutex = api("ReleaseMutex", B, H)


def mutex_name(config):
    canonical = os.path.normcase(str(config.resolve(strict=True)))
    return "Global\\HermesTeammates.AGY." + hashlib.sha256(os.fsencode(canonical)).hexdigest()


@contextlib.contextmanager
def startup_mutex(config, timeout_ms=15000):
    # The dedicated ACP thread both waits and releases; ownership is thread-affine.
    handle = ok(create_mutex(None, False, mutex_name(config)))
    try:
        status = wait(handle, timeout_ms)
        if status == 258:  # WAIT_TIMEOUT
            raise TimeoutError("AGY startup busy")
        if status not in (0, 0x80):  # WAIT_OBJECT_0 and WAIT_ABANDONED both grant ownership
            raise c.WinError(c.get_last_error())
        try:
            yield  # Even after abandonment, acquire a new watch and verify the new worker.
        finally:
            ok(release_mutex(handle))
    finally:
        close(handle)


def await_settings_read(config):
    # Never let another session's credit check trip an armed startup oplock.
    # Observe the I/O completion event only; no mutex ownership or new watch.
    handle = open_event(0x00100000, False, mutex_name(config) + ".read")  # SYNCHRONIZE
    if not handle:
        if c.get_last_error() == 2:  # no startup in progress
            return
        raise c.WinError(c.get_last_error())
    try:
        if wait(handle, 15000) != 0:
            raise TimeoutError("AGY settings observation pending")
    finally:
        close(handle)


class Watch:
    # One read-open notification. No file modification. Stop waiting on context exit.
    def __init__(self, path, *, shared=False):
        self.path = path
        self.event_name = mutex_name(path) + ".read" if shared else None
        self.read = None
        self.read_mono = None
        self.thread = None

    def __enter__(self):
        self.h = cf(str(self.path), 0x80000000, 1, None, 3, 0x40000000, None)
        if self.h == H(-1).value:
            raise c.WinError(c.get_last_error())
        try:
            self.ev = ok(event(None, True, False, self.event_name))
        except BaseException:
            close(self.h)
            raise
        self.ov = c.create_string_buffer(32)
        H.from_buffer(self.ov, 24).value = self.ev
        self.out = c.create_string_buffer(24)
        self.size = D()
        return self

    def start(self):
        self.req = struct.pack("<HHII", 1, 12, 5, 1)
        if (
            control(self.h, 0x90240, self.req, 12, self.out, 24, c.byref(self.size), self.ov)
            or c.get_last_error() != 997
        ):
            raise c.WinError(c.get_last_error())
        self.thread = threading.Thread(target=self._ack, daemon=True)
        self.thread.start()

    def _ack(self):
        status = wait(self.ev, 30000)
        if status != 0:
            self.error = c.get_last_error() if status == 0xFFFFFFFF else status
            return
        if not result(self.h, self.ov, c.byref(self.size), False):
            self.error = c.get_last_error()
            return
        ver, sz, old, new, flags, access, share = struct.unpack_from("<HHIIIIH", self.out.raw)
        self.info = (ver, sz, old, new, flags, access, share)
        now = time.time()
        now_mono = time.monotonic()
        if flags & 1:
            self.ack = struct.pack("<HHII", 1, 12, 0, 2)
            if not control(self.h, 0x90240, self.ack, 12, self.out, 24, c.byref(self.size), self.ov):
                self.error = c.get_last_error()
                return
        if (
            ver == 1
            and sz == 24
            and old == 5
            and new == 1
            and flags & 1
            and (not flags & 2 or (access & 1 and not access & 6))
        ):
            # Publish the confirmation last, after both samples are available.
            self.read_mono = now_mono
            self.read = now

    def verify(self):
        if not self.read:
            raise ValueError(("no confirmed read", getattr(self, "info", None), getattr(self, "error", None)))

    def __exit__(self, *a):
        if self.thread:
            cancel(self.h, None)
            self.thread.join(2)
        close(self.h)
        close(self.ev)
        self.h = self.ev = None
