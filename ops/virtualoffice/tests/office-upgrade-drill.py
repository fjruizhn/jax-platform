#!/usr/bin/python3 -I
"""Rehearse an Office upgrade and its rollback on a throwaway copy of the database.

A dump of the Office database is restored into a disposable MariaDB container
that only this host can reach, and the schema migrators of the previous
release, the target release and the previous release again run against it in
that order, each launched the way the migration unit launches it.  One JSON
line on stdout reports the three exits: the exit is 0 when the forward path
succeeded, 3 when it did not.  A run that never reaches the first migrator is
a refusal instead: one line on stderr, exit 1, no JSON.  Nothing of the Office
is touched: the database is a copy, the migrators log in as a throwaway
principal, and the only files written live under the temporary directory of
the run.  Whatever the exit, signals included, that directory and the
container are gone when the process ends.  OP 531.
"""
from __future__ import annotations

import argparse
from collections.abc import Iterator
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time

CONTAINER_PREFIX = 'axioma-office-drill-test-'
DATABASE = 'axioma_office'
IMAGE = 'mariadb:12.3.3'
DOCKER = 'docker'
RUNUSER = 'runuser'
OS_USER = 'officemigrate'
DB_USER = 'officedrillmigrate'
# The drill server answers with a replica identity and a name of its own, so a
# migrator pointed by mistake at the Office database fails its identity check.
SERVER_ID = '9900531'
HOSTNAME = 'axioma-office-drill'
# The data directory lives in memory, capped: a dump that does not fit makes
# the drill fail closed instead of taking the host's memory.
TMPFS = '/var/lib/mysql:rw,size=1g'
# The server settings of the Office container, minus its replica identity.
SERVER = ('--character-set-server=utf8mb4', '--collation-server=utf8mb4_uca1400_ai_ci',
          '--transaction-isolation=REPEATABLE-READ')
# Published on the loopback of this host only; docker picks the port.
PUBLISH = '127.0.0.1::3306'
START_TIMEOUT = 120
POLL_SECONDS = 1
CONNECT_TIMEOUT = 5
ENV_FILE = Path('/etc/axioma-office/migrate.env')
KEY = re.compile(r'[A-Z][A-Z0-9_]*\Z')
REVISION = re.compile(r'[0-9a-f]{40}\Z')

# What the launcher runs for the migration unit (office-pair-exec.py, mode
# office-migrate), after its chdir to the backend of the release.
MIGRATE_CODE = ("import runpy,sys;sys.path.insert(0,sys.argv[1]);"
                "runpy.run_module('office_db_migrate',run_name='__main__')")
# The migration principal gets what the provisioner grants it
# (ops/migration/provision-db-runtime.sh), and nothing more.
PRIVILEGES = 'SELECT, INSERT, UPDATE, DELETE, CREATE, DROP, ALTER, INDEX, TRIGGER, REFERENCES, CREATE VIEW'

# Root inside the throwaway reads its password there, never here; over TCP
# only, because at its first start the image runs a temporary server that
# listens on the socket alone and must never take the import.
LOGIN = 'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb -uroot --protocol=tcp -h 127.0.0.1'
ADMIN = f'{LOGIN} --batch --skip-column-names'
IMPORT = f'{LOGIN} {DATABASE}'
SQL_ERROR = re.compile(rb'ERROR \d+ \([0-9A-Z]{5}\) at line \d+')
COMPLETION = b'-- Dump completed on '
# The subcommands whose failure quotes docker's own stderr, run together into
# one line: none of them is ever fed the dump, and docker answers them with
# the cause (an image that is not on the host, a container that is gone).  The
# import is fed the dump and keeps reporting the server's error alone.
RELAYED = frozenset({'run', 'ps', 'port', 'rm'})
CAUSE_LIMIT = 240

# The protocol of the throwaway server (the docker runner, the signals, the
# removal, the TCP-only root login) is the one of office-db-backup.py, repeated
# here on purpose: that tool is installed on its own and must not change for
# the drill, and its refusals speak of a restore test, which this is not.


class DrillError(RuntimeError):
    """The drill is refused, or cannot go on: no JSON line is printed."""


class Interrupted(BaseException):
    """SIGTERM or SIGHUP reached the process: unwind, so that every finally runs.

    Not an Exception on purpose: nothing that catches ordinary errors may
    swallow it on the way out.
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


def run_docker(argv: list[str], stdin: bytes = b'', what: str = 'docker',
               hidden: tuple[str, ...] = ()) -> subprocess.CompletedProcess:
    """Run one docker invocation.

    On a failure the subcommands of RELAYED add docker's cause to the refusal,
    one line long, with every value of `hidden` cut out; the others quote
    nothing but a server error, because a failed import echoes the dump.
    """
    try:
        result = subprocess.run([DOCKER, *argv], input=stdin, capture_output=True, check=False)
    except OSError as error:
        raise DrillError(f'{what}: {DOCKER} could not be run: {error.strerror}') from error
    if result.returncode != 0:
        detail = ''
        if argv[0] in RELAYED:
            text = ''.join(' '.join(result.stderr.decode('utf-8', 'replace').split()))
            text = ''.join(char for char in text if char.isprintable())
            for secret in hidden:
                text = text.replace(secret, '[hidden]')
            detail = f' ({text[:CAUSE_LIMIT]})' if text else ''
        else:
            sql_error = SQL_ERROR.search(result.stderr)
            detail = f' ({sql_error.group().decode()})' if sql_error else ''
        raise DrillError(f'{what}: docker exited {result.returncode}{detail}')
    return result


def sql(container: str, statement: str, what: str) -> str:
    """Run SQL as root inside the container, over TCP; the password is read there, never here."""
    return run_docker(['exec', '-i', container, 'sh', '-ec', ADMIN], statement.encode(), what).stdout.decode()


def leftovers() -> list[str]:
    """Drill containers of earlier runs still on the host, by name."""
    listed = run_docker(['ps', '-a', '--filter', f'name={CONTAINER_PREFIX}', '--format', '{{.Names}}'],
                        what='listing drill containers of earlier runs').stdout.decode().split()
    return [name for name in listed if name.startswith(CONTAINER_PREFIX)]


def published_port(name: str) -> int:
    """The port docker published for the container on 127.0.0.1."""
    listed = run_docker(['port', name, '3306/tcp'], what='published port').stdout.decode().split()
    binding = re.fullmatch(r'127\.0\.0\.1:([1-9][0-9]{0,4})', listed[0]) if len(listed) == 1 else None
    if binding is None or int(binding[1]) > 65535:
        raise DrillError(f'the port docker published for {name} is not one binding on 127.0.0.1')
    return int(binding[1])


def answers_from_host(port: int) -> None:
    """From the host, the published port answers the MariaDB handshake, not a listening proxy alone."""
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=CONNECT_TIMEOUT) as stream:
            received = b''
            while len(received) < 512 and b'\x00' not in received[5:]:
                try:
                    part = stream.recv(512 - len(received))
                except TimeoutError:
                    break
                if not part:
                    break
                received += part
    except OSError as error:
        raise DrillError(f'the port published for the drill does not answer on 127.0.0.1: '
                         f'{error.strerror}') from error
    # Handshake v10: three bytes of length, the sequence, 10, then the version.
    if received[4:5] != b'\n' or b'-MariaDB-' not in received[5:]:
        raise DrillError(f'the port published for the drill does not answer the MariaDB handshake '
                         f'on 127.0.0.1:{port}')


def wait_ready(name: str) -> None:
    deadline = time.monotonic() + START_TIMEOUT
    last = ''
    while True:
        try:
            if sql(name, 'SELECT 1', f'readiness of {name}').strip() == '1':
                return
        except DrillError as error:
            # Kept, never swallowed: the timeout names it.  The readiness probe quotes no stderr.
            last = str(error)
        if time.monotonic() >= deadline:
            raise DrillError(f'{name} did not become ready within {START_TIMEOUT} seconds; last error: {last}')
        time.sleep(POLL_SECONDS)


def remove(name: str) -> None:
    """Force the container away; the proof is that docker lists no container of that name."""
    try:
        run_docker(['rm', '-f', name], what=f'removal of {name}')
    except DrillError:  # fail-soft: "No such container" is fine; the listing below is what counts
        pass
    # The name filter is a regular expression over a name docker stores with a
    # leading slash, so the names it selects are compared, not an anchored pattern.
    listed = run_docker(['ps', '-a', '--filter', f'name={name}', '--format', '{{.Names}}'],
                        what=f'listing {name}').stdout.decode().split()
    if name in listed:
        raise DrillError(f'container {name} is still present')


def read_regular(path: Path, what: str) -> bytes:
    """The bytes of a regular file reached through no symbolic link."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise DrillError(f'{what} is not a regular file: {path}')
            return stream.read()
    except OSError as error:
        raise DrillError(f'{what} cannot be read: {path}: {error.strerror}') from error


def dump_bytes(path: Path) -> bytes:
    """The dump, complete: mariadb-dump closes it with a marker that a cut file lacks."""
    data = read_regular(path, 'dump')
    if not data.rstrip(b'\n').rsplit(b'\n', 1)[-1].startswith(COMPLETION):
        raise DrillError('dump is incomplete: the closing marker of mariadb-dump is missing')
    return data


def environment(path: Path) -> dict[str, str]:
    """The migration environment as the launcher reads it: named keys, each assigned once."""
    try:
        text = read_regular(path, 'migration environment').decode('utf-8')
    except UnicodeDecodeError as error:
        raise DrillError('migration environment is not UTF-8 text') from error
    values = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line or line.startswith('#'):
            continue
        key, separator, value = line.partition('=')
        if not separator:
            raise DrillError(f'migration environment has a line without an assignment: line {number}')
        if not KEY.fullmatch(key):
            raise DrillError(f'migration environment has a key that is not a name: line {number}')
        if key in values:
            raise DrillError(f'migration environment assigns a key twice: line {number}')
        values[key] = value
    if not values:
        raise DrillError('migration environment is empty')
    if values.get('JAX_DB_NAME') != DATABASE:
        raise DrillError(f'migration environment does not name the {DATABASE} database')
    if values.get('OFFICE_DB_SERVER_ID') == SERVER_ID:
        raise DrillError(f'the Office declares the drill server id {SERVER_ID} in the migration '
                         f'environment: the drill would share its identity')
    return values


def revision(path: Path, label: str) -> tuple[Path, str]:
    """A release directory with its platform revision, as its pair manifest names it."""
    try:
        manifest = json.loads((path / 'pair-manifest.json').read_text(encoding='utf-8'))
        named = manifest['jax_platform_revision']
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise DrillError(f'{label} release has no pair manifest naming a platform revision: {path}') from error
    backend = path / 'jax-platform' / 'backend'
    if not (isinstance(named, str) and REVISION.fullmatch(named)) \
            or not (backend / '.venv' / 'bin' / 'python').is_file() or not (path / 'jax').is_dir():
        raise DrillError(f'{label} release is not an installed pair: {path}')
    return path, named


def stop(process: subprocess.Popen) -> None:
    """End the migrator's whole process group: TERM first, KILL if it does not go."""
    for number in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, number)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=10)
            return
        except subprocess.TimeoutExpired:
            continue


def migrator(step: str, release: Path, child: dict[str, str]) -> int:
    """Run the release's migrator as the migration unit does, its output relayed to stderr under the step."""
    program = shutil.which(RUNUSER)
    if program is None:
        raise DrillError(f'{RUNUSER} is not in PATH: the migrator cannot run as {OS_USER}')
    backend = release / 'jax-platform' / 'backend'
    command = [program, '-u', OS_USER, '--', str(backend / '.venv' / 'bin' / 'python'),
               '-I', '-B', '-c', MIGRATE_CODE, str(backend)]
    try:
        process = subprocess.Popen(command, cwd=backend, env=child, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    except OSError as error:
        raise DrillError(f'{step} migrator could not be started: {error.strerror}') from error
    try:
        for line in process.stdout:
            sys.stderr.write(f'[{step}] ' + line.decode('utf-8', 'replace') + ('' if line.endswith(b'\n') else '\n'))
        return process.wait()
    finally:
        # A run unwinding after a signal must not leave a migrator working on the copy.
        if process.poll() is None:
            stop(process)
        process.stdout.close()


def serve_copy(data: bytes, name: str, work: Path, password: str) -> int:
    """Start the throwaway server with the dump restored and the migration principal in it; return its port."""
    env_file = work / 'env'
    root_password = secrets.token_hex(32)
    with os.fdopen(os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
        stream.write(f'MARIADB_ROOT_PASSWORD={root_password}\nMARIADB_DATABASE={DATABASE}\n'.encode())
    # --pull never: the drill runs on the image already on this host, the one
    # production runs on; a missing image is a refusal, not a download.  The
    # password travels in the file alone, and is cut out should docker name it.
    run_docker(['run', '-d', '--pull', 'never', '--name', name, '--hostname', HOSTNAME, '--publish', PUBLISH,
                '--env-file', str(env_file), '--tmpfs', TMPFS, IMAGE, *SERVER, f'--server-id={SERVER_ID}'],
               what='container start', hidden=(root_password,))
    wait_ready(name)
    run_docker(['exec', '-i', name, 'sh', '-ec', IMPORT], data, 'import')
    # The password is hexadecimal: nothing in it needs quoting.
    sql(name, (f"CREATE USER '{DB_USER}'@'%' IDENTIFIED BY '{password}';\n"
               f"GRANT USAGE ON *.* TO '{DB_USER}'@'%';\n"
               f"GRANT {PRIVILEGES} ON `{DATABASE}`.* TO '{DB_USER}'@'%';\n"), 'migration principal')
    port = published_port(name)
    answers_from_host(port)
    return port


def rehearse(data: bytes, previous: Path, target: Path, base: dict[str, str]) -> dict[str, str]:
    """Restore the dump into a throwaway server and run the three migrators against it."""
    name = f'{CONTAINER_PREFIX}{os.getpid()}'
    work = Path(tempfile.mkdtemp(prefix='office-upgrade-drill-'))
    password = secrets.token_hex(32)
    try:
        port = serve_copy(data, name, work, password)
        child = {**base, 'JAX_DB_HOST': '127.0.0.1', 'JAX_DB_PORT': str(port), 'JAX_DB_USER': DB_USER,
                 'JAX_DB_PASSWORD': password, 'OFFICE_DB_SERVER_ID': SERVER_ID, 'OFFICE_DB_HOSTNAME': HOSTNAME,
                 'PATH': '/usr/bin:/bin'}
        steps = {}
        for step, release in (('previous', previous), ('target', target), ('rollback', previous)):
            status = migrator(step, release, {**child, 'JAX_REPO_PATH': str(release / 'jax')})
            steps[step] = 'ok' if status == 0 else 'failed'
        return steps
    finally:
        try:
            remove(name)
        finally:
            # The password in the file is throwaway and its container is gone by now.
            shutil.rmtree(work, ignore_errors=True)


class Parser(argparse.ArgumentParser):
    """A usage error is a refusal like any other: exit 1 with the standard message."""

    def error(self, message: str) -> None:
        raise DrillError(message)


def main(argv=None) -> dict[str, str]:
    parser = Parser(description='Rehearse an Office pair upgrade on a throwaway copy of its database.')
    parser.add_argument('--previous-release', required=True, type=Path)
    parser.add_argument('--target-release', required=True, type=Path)
    parser.add_argument('--dump', required=True, type=Path)
    parser.add_argument('--migrate-env', type=Path, default=ENV_FILE)
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        raise DrillError('root required')
    data = dump_bytes(args.dump)
    previous, previous_revision = revision(args.previous_release, 'previous')
    target, target_revision = revision(args.target_release, 'target')
    base = environment(args.migrate_env)
    with interruptible():
        earlier = leftovers()
        if earlier:
            # Never removed here: the container of another run belongs to that run.
            names = ' '.join(earlier)
            raise DrillError(f'drill container of an earlier run is still present: {names}; '
                             f'remove it with docker rm -f {names}')
        steps = rehearse(data, previous, target, base)
    return {'forward': 'ok' if steps['previous'] == steps['target'] == 'ok' else 'failed',
            'rollback': 'ok' if steps['rollback'] == 'ok' else 'restore_required',
            'previous': previous_revision, 'target': target_revision,
            'dump_sha256': hashlib.sha256(data).hexdigest(), 'steps': steps}


def run(argv=None) -> int:
    """The command line: 0 or 3 after the JSON line, 1 after a single refusal line on stderr."""
    try:
        verdict = main(argv)
    except DrillError as error:
        return refuse(str(error))
    except Interrupted as error:
        return refuse(f'interrupted by {error.name}')
    except Exception as error:  # fail-soft: the command line contract is one refusal line, never a traceback
        # Only the type: a message can carry a path or data, and a traceback both.
        return refuse(f'unexpected error ({type(error).__name__})')
    sys.stdout.write(json.dumps(verdict, separators=(',', ':')) + '\n')
    return 0 if verdict['forward'] == 'ok' else 3


def refuse(reason: str) -> int:
    sys.stderr.write(f'drill refused: {reason}\n')
    return 1


if __name__ == '__main__':
    raise SystemExit(run())
