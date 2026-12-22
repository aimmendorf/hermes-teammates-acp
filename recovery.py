"""Reconcile supervised attempts without trusting a recycled PID or replaying a prompt."""

import json
import os
from pathlib import Path

from .acp_lifecycle import SUPERVISED
from .teammates_host import BoardMissing


def identity(path):
    path = Path(path).resolve(strict=True)
    info = path.stat()
    return [str(path), info.st_dev, info.st_ino]


def database(conn):
    return identity(conn.execute("PRAGMA database_list").fetchone()[2])


def reservation(service, plan):
    import psutil

    board = plan["board"]
    return dict(
        pid=os.getpid(),
        birth=psutil.Process().create_time(),
        board=board,
        card=plan["kanban_task"],
        db=identity(service.host.kanban.kanban_db_path(board=board)),
    )


def dead(pid, birth):
    import psutil

    try:
        return psutil.Process(pid).create_time() != birth
    except psutil.NoSuchProcess:
        return True
    except (OSError, psutil.AccessDenied):
        return False  # Unknown owner: never steal or signal it.


def owns(conn, task, run_id, claim):
    if "db" not in claim:  # Legacy native claim.
        return True
    return (
        claim["db"] == database(conn)
        and claim["claimer"] == "hermes-teammates:" + run_id
        and task.claim_lock == claim["claimer"]
    )


def recover(service, store):
    reason = "Supervisor exited; no automatic replay."
    marker = store.conn.execute("SELECT value FROM meta WHERE key='supervised_owner'").fetchone()
    if marker:
        intent = json.loads(marker[0])
        run = intent["run_id"]
        if dead(intent["pid"], intent["birth"]):
            # A claim may have committed before the ledger row. No worker was allowed to start yet.
            if not store.conn.execute("SELECT 1 FROM runs WHERE run_id=?", (run,)).fetchone():
                try:
                    with service._connection(intent["board"]) as conn:
                        task = service.host.get_task(conn, intent["card"])
                        if (
                            database(conn) == intent["db"]
                            and task
                            and task.current_run_id is not None
                            and task.claim_lock == "hermes-teammates:" + run
                        ):
                            service.host.block_task(
                                conn, intent["card"], reason=reason, expected_run_id=task.current_run_id
                            )
                except BoardMissing:
                    pass
            store.release_supervised(run)
    for row in store.conn.execute(
        "SELECT * FROM runs WHERE kanban_claim IS NOT NULL AND "
        "(status='running' OR kanban_outcome IS NULL OR kanban_outcome LIKE 'error:%')"
    ).fetchall():
        row = dict(row)
        claim = json.loads(row["kanban_claim"])
        if not claim.get("supervised") or "birth" not in claim or not dead(row["pid"], claim["birth"]):
            continue
        run = row["run_id"]
        saved = json.loads(row["handle_json"])
        if saved.get("kind") not in SUPERVISED or SUPERVISED[saved["kind"]] != row["requested_route"]:
            continue  # Never reinterpret a supervised claim as a native child.
        handle = service.host.handle_from_dict(saved)
        if not handle.matches(row):
            continue
        if row["status"] == "running":
            if not store.finish(run, "interrupted", completed_at=service.clock(), error=reason):
                continue
            row.update(status="interrupted", error=reason)
        # Only a previously committed, verified terminal result can go to Review.
        store.set_kanban_outcome(run, service._handoff_once(row))
