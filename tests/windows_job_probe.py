"""Disposable Windows process-tree fixture, never loads a model or a Hermes profile."""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time


async def supervise(mode):
    from win_job import Job

    async def hold(job):
        argv = [sys.executable, "-B", __file__, "slow" if mode == "grace" else "child"]
        async with job.child(argv, os.getcwd(), os.environ.copy(), sys.stderr) as process:
            pid = int(await asyncio.wait_for(process.stdout.readline(), timeout=5))
            if not job.has(process.pid) or not job.has(pid) or job.has(os.getpid()):
                raise RuntimeError("Wrong job members")
            print(json.dumps([process.pid, pid]), flush=True)
            if mode == "loss":
                os._exit(0)  # Only this disposable test supervisor; deliberately bypass finally.
            start = time.monotonic()
            if mode == "abort":
                job.abort()
            elif mode != "grace":
                if mode == "stop":
                    task = asyncio.current_task()
                    assert task is not None
                    task.cancel()
                async with asyncio.timeout(0.15):
                    await asyncio.sleep(20)
        elapsed = time.monotonic() - start
        if mode == "grace" and (process.returncode != 0 or elapsed <= 3):
            raise RuntimeError(f"Slow shutdown failed: {process.returncode} after {elapsed:.2f}s")
        if mode == "abort" and (process.returncode != 1 or elapsed >= 3):
            raise RuntimeError("Abort did not immediately terminate the job")

    with Job() as job:
        try:
            await hold(job)
        except asyncio.CancelledError:
            if mode != "stop":
                raise
        except TimeoutError:
            if mode != "timeout":
                raise
        else:
            if mode not in ("grace", "abort"):
                raise RuntimeError("Expected forced shutdown")
        if job.count():
            raise RuntimeError("Job not empty")


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "grandchild":
        time.sleep(30)
    elif mode in ("child", "slow"):
        p = subprocess.Popen([sys.executable, "-B", __file__, "grandchild"], stdin=subprocess.DEVNULL)
        print(p.pid, flush=True)
        if mode == "slow":
            sys.stdin.buffer.read()  # Flush logs only after the supervisor closes stdin.
            time.sleep(3.5)
            p.terminate()
        p.wait(timeout=35)
    elif mode in ("loss", "timeout", "stop", "grace", "abort"):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        asyncio.run(supervise(mode))
