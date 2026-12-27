"""Deploy a trusted local hermes-teammates checkout. No downloads or deletions."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time

from ruamel.yaml import YAML, YAMLError  # Same safe loader as Hermes roster files.


NAME = 'hermes-teammates'
RESTART_TIMEOUT = 60


def options(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    default = Path.home() / '.hermes'
    if os.name == 'nt' and os.getenv('LOCALAPPDATA'):
        default = Path(os.environ['LOCALAPPDATA']) / 'hermes'
    parser.add_argument('--src', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--hermes-home', type=Path, default=os.getenv('HERMES_HOME') or default)
    for flag in ('dst', 'roster-src', 'roster-dst', 'backup-dir'):
        parser.add_argument('--' + flag, type=Path)
    parser.add_argument('--wait-idle', type=float, default=0)
    parser.add_argument('--poll-interval', type=float, default=3)
    parser.add_argument('--hermes-exe', default='hermes')
    for flag in ('dry-run', 'yes', 'no-restart', 'allow-roster-without-restart'):
        parser.add_argument('--' + flag, action='store_true')
    args = parser.parse_args(argv)
    if not (0 <= args.wait_idle < math.inf and 0 < args.poll_interval < math.inf):
        parser.error('expected finite --wait-idle >= 0 and --poll-interval > 0')
    return args


def checked(path):
    path = path.expanduser().absolute()
    for part in (path, *path.parents):
        if sys.platform == 'darwin' and part in (Path('/var'), Path('/tmp')):
            continue  # System aliases for /private/var and /private/tmp.
        if part.is_symlink() or getattr(os.path, 'isjunction', lambda _: False)(part):
            raise ValueError(f'unsafe path alias: {part}')
    resolved = path.resolve()
    if any(p.lower() == '.git' for p in (*path.parts, *resolved.parts)):
        raise ValueError(f'unsafe path alias: {path}')
    path = resolved
    for parent in path.parents:
        if parent.exists() and not parent.is_dir():
            raise ValueError(f'not a directory: {parent}')
    if path.is_file() and path.stat().st_nlink != 1:
        raise ValueError(f'hard link: {path}')
    return path


def separate(paths):
    seen = []
    for path in paths:
        if any(path == p or path in p.parents or p in path.parents for p in seen):
            raise ValueError(f'overlapping deploy paths: {path}')
        seen.append(path)


def read(path):
    if not checked(path).is_file():
        raise ValueError(f'expected regular file: {path}')
    return path.read_bytes()


def validate_roster(data, validator, filename):
    raw = YAML(typ='safe').load(data.decode('utf-8'))
    if not isinstance(raw, dict) or set(raw) != {'teammates'} or not isinstance(raw['teammates'], dict):
        raise ValueError('roster must contain exactly one teammates mapping')
    # Run the trusted source snapshot, without importing stale bytecode or writing pyc.
    namespace = runpy.run_path(str(filename))
    if read(filename) != validator:
        raise ValueError('source validator changed during preflight')
    errors = namespace['parse'](raw)['config_errors']
    if errors:
        raise ValueError('config_errors: ' + '; '.join(errors))


def deployable(rel):
    for part in rel.parts:
        name = part.lower()
        if (name.startswith('.') or name in {'__pycache__', 'venv', 'node_modules', 'build', 'dist', 'cache', 'teammates.yaml', 'config.yaml', 'auth.json'}
                or 'secret' in name or 'credential' in name or 'token' in name
                or name.startswith(('id_rsa', 'id_ed25519'))
                or name.endswith(('.diff', '.patch', '.pyc', '.pyo', '.pem', '.key', '.p12', '.env', '.log', '.sqlite', '.db'))):
            return False
    return True


def sources(src, staged):
    if (src / '.git').exists():
        listing = subprocess.check_output(['git', '-C', str(src), 'ls-files', '-z', '--cached'])
        paths = [Path(os.fsdecode(p)) for p in listing.split(b'\0') if p]
    else:
        paths = []
        def fail(error):
            raise error
        for root, dirs, files in os.walk(src, onerror=fail):
            base = Path(root).relative_to(src)
            dirs[:] = [d for d in dirs if deployable(base / d)]
            for d in dirs:
                checked(src / base / d)
            paths.extend(base / f for f in files)
    snapshot = {}
    for rel in sorted(paths):
        if rel.anchor or '..' in rel.parts or rel in snapshot:
            raise ValueError(f'unsafe source entry: {rel}')
        if deployable(rel) and src / rel != staged:
            snapshot[rel] = read(src / rel)
    manifest = YAML(typ='safe').load(snapshot.get(Path('plugin.yaml'), b'').decode('utf-8'))
    if not isinstance(manifest, dict) or manifest.get('name') != NAME:
        raise ValueError(f'expected plugin.yaml with name: {NAME}')
    return snapshot


def alive(pid):
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            error = ctypes.get_last_error()
            if error == 87:  # ERROR_INVALID_PARAMETER: no such PID
                return False
            raise ctypes.WinError(error)
        handle = wintypes.HANDLE(handle)
        try:
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                raise ctypes.WinError(ctypes.get_last_error())
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except ProcessLookupError:
        return False


def gateway(home):
    state = json.loads(read(home / 'gateway_state.json'))
    pid_file = home / 'gateway.pid'
    record = json.loads(read(pid_file)) if pid_file.exists() else state
    pid = record.get('pid') if isinstance(record, dict) else record
    if not isinstance(state, dict) or type(pid) is not int or not 0 < pid <= 0x7fffffff:
        raise ValueError('invalid gateway state or pid')
    if type(state.get('pid')) is not int or state['pid'] != pid or not alive(pid):
        raise ValueError('gateway pid mismatch or not live')
    stamp = state.get('updated_at')
    if isinstance(stamp, str):
        try:
            stamp = float(stamp)
        except ValueError:
            date = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            stamp = date.timestamp()
    if type(stamp) not in (int, float) or not 0 <= time.time() - stamp <= 120:
        raise ValueError('stale or invalid gateway updated_at')
    for key in ('status', 'gateway_state', 'gateway_status'):
        if key in state and state[key] not in ('running', 'ready', 'healthy', 'online', 'connected', 'idle', 'busy', 'ok'):
            raise ValueError(f'unhealthy gateway {key}')
    agents, work = state.get('active_agents'), state.get('active_work')
    if (type(agents) is not int or agents < 0
            or (work is not None and not isinstance(work, list))):
        raise ValueError('invalid active_agents or active_work')
    return pid, bool(agents or work)


def wait_gateway(home, args, old=None):
    deadline = time.monotonic() + (args.wait_idle if old is None else RESTART_TIMEOUT)
    while True:
        try:
            pid, busy = gateway(home)
        except (OSError, ValueError, OverflowError) as error:
            if old is None:
                raise
            reason = str(error)
        else:
            if old is not None:
                if pid != old and not alive(old):
                    return pid
                reason = f'gateway PID {old} not retired'
            elif not busy or args.yes:
                return pid
            else:
                reason = 'gateway busy: active_agents or active_work'
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError(reason)
        time.sleep(min(remaining, args.poll_interval))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def previous(path):
    return read(path) if checked(path).exists() else None


def install(path, data, expected=None):
    checked(path).parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        tmp = Path(temp.name)
        try:
            temp.write(data)
            temp.close()
            digest = sha(data)
            if sha(read(tmp)) != digest or previous(path) != expected:
                raise ValueError(f'content changed before replace: {path}')
            os.replace(tmp, path)
            if sha(read(path)) != digest:
                raise ValueError(f'SHA256 verification failed: {path}')
        finally:
            temp.close()
            tmp.unlink(missing_ok=True)


def deploy(args, run):
    if args.roster_src and args.no_restart and not args.allow_roster_without_restart:
        raise ValueError('--no-restart with roster requires --allow-roster-without-restart')
    home, src = checked(args.hermes_home), checked(args.src)
    dst = checked(args.dst or home / 'plugins' / NAME)
    backups = checked(args.backup_dir or home / 'backups')
    roster = checked(args.roster_dst or home / 'teammates.yaml')
    staged = checked(args.roster_src) if args.roster_src else None
    protected = [dst, backups, roster, home / 'gateway.pid', home / 'gateway_state.json']
    separate([src, *protected])
    if staged:
        separate([staged, *protected])
    for directory in (src, dst, backups):
        if directory.exists() and not directory.is_dir():
            raise ValueError(f'expected directory: {directory}')
    files = sources(src, staged)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    archive = backups / f'{NAME}-deploy-{stamp}'
    saved = backups / f'teammates-before-deploy-{stamp}.yaml'
    if checked(archive).exists() or checked(saved).exists():
        raise ValueError('backup name collision')
    if staged:
        data = read(staged)
        validator = Path('teammates_config.py')
        validate_roster(data, files[validator], src / validator)
        prior = previous(roster)
    changes = []
    for rel, content in files.items():
        before = previous(dst / rel)
        if before != content:
            changes.append((rel, content, before))
    command = [args.hermes_exe, 'gateway', 'restart'] + (['--yes'] if args.yes else [])
    if not args.no_restart and run is subprocess.run and not shutil.which(args.hermes_exe):
        raise ValueError(f'executable not found: {args.hermes_exe}')
    print(f'HERMES_HOME={home} source={src} destination={dst} dry-run={args.dry_run}', flush=True)
    for rel, _, before in changes:
        if before is not None:
            print('backup', dst / rel, '->', archive / rel, flush=True)
    for rel, content, _ in changes:
        print('install', src / rel, '->', dst / rel, 'SHA256', sha(content), flush=True)
    print('skip restart' if args.no_restart else f'run {command!r}; verify live new PID', flush=True)
    if staged:
        if prior is not None:
            print('backup', roster, '->', saved, flush=True)
        print('install', staged, '->', roster, 'SHA256', sha(data), flush=True)
    old = wait_gateway(home, args)
    if args.dry_run:
        return
    for rel, _, before in changes:
        if before is not None:
            install(archive / rel, before)
    pid, busy = gateway(home)
    if pid != old or (busy and not args.yes):
        raise ValueError('gateway changed or became busy during backup')
    for rel, content, before in changes:
        install(dst / rel, content, before)
    if not args.no_restart:
        if gateway(home)[0] != old:
            raise ValueError('gateway changed during sync')
        result = run(command, env=dict(os.environ, HERMES_HOME=str(home)), stdin=subprocess.DEVNULL)
        if result.returncode:
            raise ValueError(f'gateway restart failed: exit {result.returncode}')
        new = wait_gateway(home, args, old)
        print(f'gateway PID {old} -> {new}', flush=True)
    if staged:
        if prior is not None:
            install(saved, prior)
        install(roster, data, prior)


def main(argv=None, *, run=None):
    args = options(argv)
    try:
        deploy(args, run or subprocess.run)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, SyntaxError, YAMLError, subprocess.SubprocessError) as error:
        print(f'deploy failed: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
