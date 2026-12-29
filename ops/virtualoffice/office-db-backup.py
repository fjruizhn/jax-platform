#!/usr/bin/python3 -I
"""Back up the Office database, proving first that the backup restores.

The dump is taken from the Office's own MariaDB container, bcrypt password
hashes are redacted, and a throwaway container restores the redacted dump and
counts what came back.  Only when those counts sit within the live counts taken
around the dump is anything written to the output directory, together with a
receipt.  The root password never leaves the production container: every
command reads it from the secret mounted there.  Whatever fails, short of a
SIGKILL, the output directory ends as it began; during the restore test SIGTERM
and SIGHUP unwind the run instead of killing it, so the throwaway container
never outlives it.  OP 531.
"""
from __future__ import annotations

import argparse
from collections.abc import Iterator
import contextlib
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time


CONTAINER = 'axioma-office-mariadb'
COMPOSE_ENV = Path('/etc/axioma-office/mariadb/compose.env')
IMAGE = 'mariadb:12.3.3'
DOCKER = 'docker'
OWNER = (0, 0)
HASH = re.compile(rb"\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}")
REDACTED = b'<HASH-REDACTADO-EN-EL-BACKUP>'

DATABASE = 'axioma_office'
SECRET = '/run/secrets/office_mariadb_root_password'
ADMIN = f'MYSQL_PWD="$(cat {SECRET})" exec mariadb -uroot --batch --skip-column-names'
DUMP = (f'MYSQL_PWD="$(cat {SECRET})" exec mariadb-dump -uroot --single-transaction --quick '
        f'--routines --triggers --events --hex-blob --default-character-set=utf8mb4 {DATABASE}')
TABLES_SQL = (f"SELECT table_name FROM information_schema.tables WHERE table_schema = '{DATABASE}' "
              f"AND table_type = 'BASE TABLE' ORDER BY table_name;")
ROUTINES_SQL = f"SELECT COUNT(*) FROM information_schema.routines WHERE routine_schema = '{DATABASE}';"
TRIGGERS_SQL = f"SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema = '{DATABASE}';"
COMPLETION = b'-- Dump completed on '
SQL_ERROR = re.compile(rb'ERROR \d+ \([0-9A-Z]{5}\) at line \d+')

RESTORE_PREFIX = 'axioma-office-restore-test-'
# The throwaway container is reached over TCP only: at its first start the
# image runs a temporary socket-only server that must never take the import.
RESTORE_LOGIN = 'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb -uroot --protocol=tcp -h 127.0.0.1'
RESTORE_ADMIN = f'{RESTORE_LOGIN} --batch --skip-column-names'
RESTORE_IMPORT = f'{RESTORE_LOGIN} {DATABASE}'
# The data directory lives in memory, capped: a database that does not fit
# makes the restore test fail closed instead of taking the host's memory.
RESTORE_TMPFS = '/var/lib/mysql:rw,size=1g'
# The server settings of the production container, minus the replica identity,
# plus a silent scheduler: a restored dump must not run its events.
RESTORE_SERVER = ('--character-set-server=utf8mb4', '--collation-server=utf8mb4_uca1400_ai_ci',
                  '--transaction-isolation=REPEATABLE-READ', '--event-scheduler=DISABLED')
START_TIMEOUT = 120
POLL_SECONDS = 1


class BackupError(RuntimeError):
    """The backup is refused: nothing has been left in the output directory."""


class Interrupted(BaseException):
    """SIGTERM or SIGHUP reached the process: unwind, so that every finally runs.

    Not an Exception on purpose: nothing that catches ordinary errors, or
    refusals, may swallow it on the way out.
    """

    def __init__(self, number: int) -> None:
        self.name = signal.Signals(number).name
        super().__init__(self.name)


@contextlib.contextmanager
def interruptible() -> Iterator[None]:
    """While active, SIGTERM and SIGHUP raise Interrupted instead of killing the process outright."""
    def raise_interrupted(number: int, _frame) -> None:
        raise Interrupted(number)

    previous = {sig: signal.signal(sig, raise_interrupted) for sig in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def run_docker(argv: list[str], stdin: bytes = b'', what: str = 'docker') -> subprocess.CompletedProcess:
    """Run one docker invocation.  Its stderr is never echoed: a failed import quotes the dump back."""
    try:
        result = subprocess.run([DOCKER, *argv], input=stdin, capture_output=True, check=False)
    except OSError as error:
        raise BackupError(f'{what}: {DOCKER} could not be run: {error.strerror}') from error
    if result.returncode != 0:
        sql_error = SQL_ERROR.search(result.stderr)
        detail = f' ({sql_error.group().decode()})' if sql_error else ''
        raise BackupError(f'{what}: docker exited {result.returncode}{detail}')
    return result


def admin(container: str, sql: str) -> str:
    """Run SQL as root inside the container; the password is read there, never here."""
    command = ['exec', '-i', container, 'sh', '-ec', ADMIN]
    return run_docker(command, sql.encode(), f'query on {container}').stdout.decode()


def require_complete(data: bytes) -> None:
    if not data.rstrip(b'\n').rsplit(b'\n', 1)[-1].startswith(COMPLETION):
        raise BackupError('dump is incomplete: the closing marker of mariadb-dump is missing')


def dump(container: str) -> bytes:
    command = ['exec', '-i', container, 'sh', '-ec', DUMP]
    data = run_docker(command, what=f'dump of {container}').stdout
    require_complete(data)
    return data


def redact(data: bytes) -> tuple[bytes, int]:
    """Replace every bcrypt hash; the count is how many are still there afterwards."""
    clean = HASH.subn(REDACTED, data)[0]
    return clean, len(HASH.findall(clean))


def quoted(name: str) -> str:
    return '`' + name.replace('`', '``') + '`'


def count_with(container: str, run_sql) -> dict[str, int]:
    """One key per base table with its row count, plus the routine and trigger counts."""
    tables = [line.strip() for line in run_sql(container, TABLES_SQL).splitlines() if line.strip()]
    statements = [f'SELECT COUNT(*) FROM {quoted(DATABASE)}.{quoted(table)};' for table in tables]
    rows = run_sql(container, '\n'.join(statements + [ROUTINES_SQL, TRIGGERS_SQL])).split()
    if len(rows) != len(tables) + 2:
        raise BackupError(f'row counts of {container} are incomplete')
    try:
        numbers = [int(row) for row in rows]
    except ValueError as error:
        raise BackupError(f'row counts of {container} are not numbers') from error
    counts = {f'table:{table}': number for table, number in zip(tables, numbers)}
    counts['routines'], counts['triggers'] = numbers[-2:]
    return counts


def counts(container: str) -> dict[str, int]:
    return count_with(container, admin)


def restore_admin(container: str, sql: str) -> str:
    command = ['exec', '-i', container, 'sh', '-ec', RESTORE_ADMIN]
    return run_docker(command, sql.encode(), f'restore test failed (query on {container})').stdout.decode()


def leftovers() -> list[str]:
    """Restore test containers of earlier runs still on the host, by name."""
    listed = run_docker(['ps', '-a', '--filter', f'name={RESTORE_PREFIX}', '--format', '{{.Names}}'],
                        what='listing restore test containers of earlier runs').stdout.decode().split()
    return [name for name in listed if name.startswith(RESTORE_PREFIX)]


def restore_test(data: bytes, image: str = IMAGE) -> dict[str, int]:
    """Restore the redacted dump into a throwaway container and count what came back."""
    with interruptible():
        earlier = leftovers()
        if earlier:
            # Never removed here: the container of another run belongs to that run.
            names = ' '.join(earlier)
            raise BackupError(f'restore test container of an earlier run is still present: {names}; '
                              f'remove it with docker rm -f {names}')
        name = f'{RESTORE_PREFIX}{os.getpid()}-{int(time.time())}'
        staging_dir = Path(tempfile.mkdtemp(prefix='office-backup-restore-'))
        try:
            env_file = staging_dir / 'env'
            payload = f'MARIADB_ROOT_PASSWORD={secrets.token_urlsafe(32)}\nMARIADB_DATABASE={DATABASE}\n'
            with os.fdopen(os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
                stream.write(payload.encode())
            # --pull never: the restore runs on the image already on this host,
            # the one production runs on; a missing image is a refusal, not a download.
            run_docker(['run', '-d', '--pull', 'never', '--name', name, '--network', 'none',
                        '--env-file', str(env_file), '--tmpfs', RESTORE_TMPFS, image, *RESTORE_SERVER],
                       what='restore test failed (container start)')
            wait_ready(name)
            run_docker(['exec', '-i', name, 'sh', '-ec', RESTORE_IMPORT], data, 'restore test failed (import)')
            return count_with(name, restore_admin)
        finally:
            try:
                remove(name)
            finally:
                # The password in the file is throwaway and its container is gone by now.
                shutil.rmtree(staging_dir, ignore_errors=True)


def wait_ready(name: str) -> None:
    deadline = time.monotonic() + START_TIMEOUT
    last = ''
    while True:
        try:
            if restore_admin(name, 'SELECT 1').strip() == '1':
                return
        except BackupError as error:
            # Kept, never swallowed: the timeout names it.  run_docker quotes no stderr.
            last = str(error)
        if time.monotonic() >= deadline:
            raise BackupError(f'restore test failed: {name} did not become ready within {START_TIMEOUT} seconds; '
                              f'last error: {last}')
        time.sleep(POLL_SECONDS)


def remove(name: str) -> None:
    """Force the container away; the proof is that docker lists no container of that name."""
    try:
        run_docker(['rm', '-f', name], what=f'restore test failed (removal of {name})')
    except BackupError:  # fail-soft: "No such container" is fine; the listing below is what counts
        pass
    # The name filter is a regular expression over a name docker stores with a
    # leading slash, so the names it selects are compared, not an anchored pattern.
    listed = run_docker(['ps', '-a', '--filter', f'name={name}', '--format', '{{.Names}}'],
                    what=f'restore test failed (listing {name})').stdout.decode().split()
    if name in listed:
        raise BackupError(f'restore test failed: container {name} is still present')


def verify_restore(restored: dict, before: dict, after: dict) -> None:
    """Rows may move while the dump is taken; routines and triggers may not."""
    for key in sorted(set(restored) - set(after)):
        raise BackupError(f'restored database has {key}, which the live database no longer has')
    for key in sorted(after):
        if key not in restored:
            raise BackupError(f'restored database has no {key}')
        if key not in before:
            raise BackupError(f'{key} appeared in the live database while it was being dumped')
        if key in ('routines', 'triggers'):
            if not before[key] == restored[key] == after[key]:
                raise BackupError(f'{key} differ: {before[key]} live, {restored[key]} restored, '
                                  f'{after[key]} live afterwards')
        elif not before[key] <= restored[key] <= after[key]:
            raise BackupError(f'{key}: {restored[key]} rows restored, outside the live bounds '
                              f'{before[key]} to {after[key]}')


def dump_name(now: datetime) -> str:
    return f'{DATABASE}-{now:%Y%m%dT%H%M%SZ}.sql'


def staging(name: str) -> str:
    """The private name a file of this run is written under until it is complete."""
    return f'.{name}.{os.getpid()}.tmp'


def stage(output_dir: Path, name: str, payload: bytes) -> Path:
    """Write one file under its staging name, complete and synced on disk."""
    staged = output_dir / staging(name)
    try:
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), 0o600)
    except OSError as error:
        raise BackupError(f'could not write {output_dir / name}: {error.strerror}') from error
    return staged


def land(staged: Path, final: Path) -> None:
    """Give a staged file its final name; a hard link refuses an existing name, so no backup overwrites another."""
    try:
        os.link(staged, final)
    except FileExistsError as error:
        raise BackupError(f'{final} already exists') from error
    except OSError as error:
        raise BackupError(f'could not publish {final}: {error.strerror}') from error


def discard(output_dir: Path, name: str) -> None:
    """Take the output directory back to empty: it was empty when the run started."""
    files = (name, name + '.sha256', 'receipt.json')
    for leftover in files + tuple(staging(file) for file in files):
        try:
            os.unlink(output_dir / leftover)
        except FileNotFoundError:
            continue
        except OSError as error:
            raise BackupError(f'{output_dir / leftover} is still there after a failed run: '
                              f'{error.strerror}') from error


def publish(output_dir: Path, name: str, payload: bytes) -> None:
    """Land one file under its final name only once it is complete on disk."""
    staged = stage(output_dir, name, payload)
    land(staged, output_dir / name)
    staged.unlink()


def sync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as error:
        raise BackupError(f'could not sync {path}: {error.strerror}') from error


def write(data: bytes, output_dir: Path, now: datetime) -> tuple[Path, str]:
    """Publish the redacted dump and its sha256 sidecar together or not at all; return path and digest."""
    name = dump_name(now)
    digest = hashlib.sha256(data).hexdigest()
    try:
        staged_dump = stage(output_dir, name, data)
        staged_sidecar = stage(output_dir, name + '.sha256', f'{digest}  {name}\n'.encode())
        land(staged_dump, output_dir / name)
        land(staged_sidecar, output_dir / (name + '.sha256'))
        staged_dump.unlink()
        staged_sidecar.unlink()
        sync_dir(output_dir)
    except BaseException:
        discard(output_dir, name)
        raise
    return output_dir / name, digest


def declared_server_id(path: Path) -> int:
    """The server id the Office declares for its database in the compose environment."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise BackupError(f'{path} is not a regular file')
            text = os.read(fd, 1 << 20).decode('utf-8')
        finally:
            os.close(fd)
    except OSError as error:
        raise BackupError(f'could not read {path}: {error.strerror}') from error
    values = []
    for line in text.splitlines():
        key, separator, value = line.strip().partition('=')
        if separator and key.strip() == 'OFFICE_DB_SERVER_ID':
            values.append(value.strip().strip('"\''))
    if len(values) != 1 or not (values[0].isascii() and values[0].isdigit()):
        raise BackupError(f'OFFICE_DB_SERVER_ID must be declared once, as a number, in {path}')
    return int(values[0])


def server_id(container: str) -> int:
    answer = admin(container, 'SELECT @@server_id;').strip()
    if not (answer.isascii() and answer.isdigit()):
        raise BackupError(f'{container} did not answer @@server_id with a number')
    return int(answer)


def checked_dir(raw: Path) -> Path:
    """The output directory exists, is reached through no symbolic link, is owned by OWNER, 0700 and empty."""
    if not raw.is_absolute():
        raise BackupError('output directory must be an absolute path')
    if '..' in raw.parts:
        raise BackupError('output directory must be given without ..')
    path = Path(raw.anchor)
    try:
        info = os.lstat(path)
        for part in raw.parts[1:]:
            path /= part
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                raise BackupError(f'output directory path goes through a symbolic link: {path}')
    except FileNotFoundError as error:
        raise BackupError(f'output directory does not exist: {raw}') from error
    if not stat.S_ISDIR(info.st_mode):
        raise BackupError(f'output directory is not a directory: {path}')
    if (info.st_uid, info.st_gid) != OWNER:
        raise BackupError(f'output directory is owned by {info.st_uid}:{info.st_gid}, '
                          f'expected {OWNER[0]}:{OWNER[1]}')
    if stat.S_IMODE(info.st_mode) != 0o700:
        raise BackupError(f'output directory mode is {stat.S_IMODE(info.st_mode):o}, expected 700')
    if any(path.iterdir()):
        raise BackupError(f'output directory is not empty: {path}')
    return path


class Parser(argparse.ArgumentParser):
    """A usage error is a refusal like any other: exit 1 with the standard message."""

    def error(self, message: str) -> None:
        raise BackupError(message)


def main(argv=None) -> int:
    parser = Parser(description='Back up the Office database once a restore of it is proven.')
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--container', default=CONTAINER)
    parser.add_argument('--compose-env', type=Path, default=COMPOSE_ENV)
    parser.add_argument('--image', default=IMAGE)
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        raise BackupError('root required')
    output_dir = checked_dir(args.output_dir)
    expected = declared_server_id(args.compose_env)
    actual = server_id(args.container)
    if actual != expected:
        raise BackupError(f'server identity differs: {args.container} reports @@server_id {actual}, '
                          f'{args.compose_env} declares {expected}')
    before = counts(args.container)
    data = dump(args.container)
    after = counts(args.container)
    clean, remaining = redact(data)
    if remaining or HASH.search(clean):
        raise BackupError('password hash was not redacted')
    require_complete(clean)
    restored = restore_test(clean, args.image)
    verify_restore(restored, before, after)
    now = datetime.now(timezone.utc)
    try:
        dump_path, digest = write(clean, output_dir, now)
        receipt = {
            'dump': str(dump_path), 'sha256': digest, 'bytes': len(clean),
            'tables': sum(key.startswith('table:') for key in restored),
            'routines': restored['routines'], 'triggers': restored['triggers'],
            'restore_test': 'ok', 'server_id': actual, 'finished_at': f'{now:%Y-%m-%dT%H:%M:%SZ}',
        }
        line = json.dumps(receipt, separators=(',', ':'))
        publish(output_dir, 'receipt.json', (line + '\n').encode())
        sync_dir(output_dir)
    except BaseException:
        # The names follow from `now`, so they are known even when write itself raised.
        discard(output_dir, dump_name(now))
        raise
    sys.stdout.write(line + '\n')
    return 0


def run(argv=None) -> int:
    """The command line: 0, or 1 after a single refusal line on stderr."""
    try:
        return main(argv)
    except BackupError as error:
        return refuse(str(error))
    except Interrupted as error:
        return refuse(f'interrupted by {error.name}')
    except Exception as error:  # fail-soft: the command line contract is one refusal line, never a traceback
        # Only the type: a message can carry a path or data, and a traceback both.
        return refuse(f'unexpected error ({type(error).__name__})')


def refuse(reason: str) -> int:
    sys.stderr.write(f'office backup refused: {reason}\n')
    return 1


if __name__ == '__main__':
    raise SystemExit(run())
