#!/usr/bin/env bash
# Disposable proof of the Office database backup: a real MariaDB, a real dump, a real restore (OP 531).
# It never touches the production database: everything lives in one throwaway
# container on tmpfs and in one temporary directory, both removed on exit.
set -euo pipefail
umask 077

command -v docker >/dev/null || { echo 'SKIP: docker is not available' >&2; exit 77; }
[[ $(id -u) == 0 ]] || { echo 'run this drill with sudo -n only' >&2; exit 2; }
ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
BACKUP="$ROOT_DIR/ops/virtualoffice/office-db-backup.py"
IMAGE=mariadb:12.3.3
SERVER_ID=990099
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
CONTAINER="office-backup-drill-$STAMP"
SECRET=/run/secrets/office_mariadb_root_password
docker image inspect "$IMAGE" >/dev/null || { echo "$IMAGE is not on this host; the drill never pulls" >&2; exit 2; }

TEMP=$(mktemp -d /tmp/office-backup-drill.XXXXXX)
cleanup() { docker rm -f "$CONTAINER" >/dev/null 2>&1 || true; rm -rf "$TEMP"; }
trap cleanup EXIT
fail() { echo "office backup drill failed: $*" >&2; exit 1; }

# The same secret mount, server settings and database name as the production
# compose file; the data directory is tmpfs so nothing reaches /var/lib.
mkdir -p "$TEMP/secrets"
openssl rand -hex 24 > "$TEMP/secrets/office_mariadb_root_password"
chmod 400 "$TEMP/secrets/office_mariadb_root_password"
docker run -d --name "$CONTAINER" --pull never --network none \
  -v "$TEMP/secrets/office_mariadb_root_password:$SECRET:ro" \
  -e MARIADB_ROOT_PASSWORD_FILE="$SECRET" -e MARIADB_DATABASE=axioma_office \
  --tmpfs /var/lib/mysql:rw,size=1g \
  "$IMAGE" --character-set-server=utf8mb4 --collation-server=utf8mb4_uca1400_ai_ci \
  --transaction-isolation=REPEATABLE-READ --server-id="$SERVER_ID" >/dev/null
# Over TCP, as the backup script does: at first start the image runs a
# temporary socket-only server, and the seed must reach the final one.
admin() { docker exec -i "$CONTAINER" sh -ec 'MYSQL_PWD="$(cat /run/secrets/office_mariadb_root_password)" exec mariadb -uroot --protocol=tcp -h 127.0.0.1 --batch --skip-column-names'; }
ready=
for _ in $(seq 1 120); do
  if printf 'SELECT 1;\n' | admin >/dev/null 2>&1; then ready=1; break; fi
  sleep 1
done
[[ -n $ready ]] || fail 'the drill database did not become ready'
# The removal proof the backup script relies on must see a container that exists.
[[ $(docker ps -a --filter "name=$CONTAINER" --format '{{.Names}}') == "$CONTAINER" ]] || fail 'docker did not list the drill container by name'

# Two tables with rows, bcrypt hashes under both the common and the uncommon
# prefix, and one routine and one trigger whose definer the restore container
# will not have, exactly as production definers are absent there.
HASH_B='$2b$12$'"$(printf 'a%.0s' {1..53})"
HASH_Y='$2y$10$'"$(printf '.%.0s' {1..53})"
printf '%s\n' "CREATE USER 'drill_owner'@'localhost' ACCOUNT LOCK;
USE axioma_office;
CREATE TABLE drill_users (id INT PRIMARY KEY, email VARCHAR(255) NOT NULL, password_hash VARCHAR(255) NOT NULL) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_uca1400_ai_ci;
CREATE TABLE drill_facts (id INT PRIMARY KEY AUTO_INCREMENT, note VARCHAR(255) NOT NULL) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_uca1400_ai_ci;
CREATE DEFINER='drill_owner'@'localhost' PROCEDURE drill_user_count() SELECT COUNT(*) FROM drill_users;
CREATE TRIGGER drill_facts_before_insert BEFORE INSERT ON drill_facts FOR EACH ROW SET NEW.note = NEW.note;
INSERT INTO drill_users VALUES (1,'one@example.test','$HASH_B'),(2,'two@example.test','$HASH_Y'),(3,'three@example.test','not-a-hash');
INSERT INTO drill_facts (note) VALUES ('primera'),('segunda'),('tercera');" | admin 2> "$TEMP/seed.err" \
  || { cat "$TEMP/seed.err" >&2; fail 'seeding the drill database failed'; }
[[ $(printf 'SELECT @@server_id;\n' | admin 2> /dev/null) == "$SERVER_ID" ]] || fail 'the drill database does not report its own server id'

printf 'OFFICE_DB_SERVER_ID=%s\n' "$SERVER_ID" > "$TEMP/compose.env"
install -d -o root -g root -m 0700 "$TEMP/out"
status=0
python3 -I "$BACKUP" --output-dir "$TEMP/out" --container "$CONTAINER" --compose-env "$TEMP/compose.env" \
  > "$TEMP/stdout" 2> "$TEMP/stderr" || status=$?
if [[ $status != 0 ]]; then cat "$TEMP/stderr" >&2; fail "the backup exited $status"; fi

[[ $(wc -l < "$TEMP/stdout") == 1 ]] || fail 'the backup did not print exactly one line'
python3 -I - "$SERVER_ID" "$TEMP/stdout" "$TEMP/out/receipt.json" <<'PY'
import json, sys
from pathlib import Path

server_id, stdout, receipt_path = int(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
printed = json.loads(stdout.read_text(encoding="utf-8"))
assert printed == receipt, "stdout and receipt.json differ"
assert list(receipt) == ["dump", "sha256", "bytes", "tables", "routines", "triggers",
                         "restore_test", "server_id", "finished_at"], list(receipt)
assert receipt["restore_test"] == "ok", receipt
assert receipt["server_id"] == server_id, receipt
assert (receipt["tables"], receipt["routines"], receipt["triggers"]) == (2, 1, 1), receipt
finished = receipt["finished_at"]
assert len(finished) == 20 and finished[19] == "Z", finished
dump_name = "axioma_office-" + finished[:19].replace("-", "").replace(":", "") + "Z.sql"
assert receipt["dump"] == str(receipt_path.parent / dump_name), receipt
assert receipt["bytes"] == Path(receipt["dump"]).stat().st_size, receipt
PY
DUMPS=("$TEMP"/out/axioma_office-*.sql)
[[ ${#DUMPS[@]} == 1 && -f ${DUMPS[0]} ]] || fail 'the output directory does not hold exactly one dump'
DUMP=${DUMPS[0]}
[[ $(stat -c '%a' "$DUMP") == 600 ]] || fail 'the dump is not 0600'
SHA=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["sha256"])' "$TEMP/out/receipt.json")
[[ $(sha256sum "$DUMP" | awk '{print $1}') == "$SHA" ]] || fail 'the receipt digest is not the digest of the dump'
[[ $(cd "$TEMP/out" && sha256sum -c --quiet "$(basename "$DUMP").sha256" && echo ok) == ok ]] || fail 'the sha256 sidecar does not verify'
[[ $(grep -c -E '\$2[aby]\$[0-9]{2}\$[./A-Za-z0-9]{53}' "$DUMP") == 0 ]] || fail 'a password hash survived in the dump'
[[ $(grep -o -F '<HASH-REDACTADO-EN-EL-BACKUP>' "$DUMP" | wc -l) == 2 ]] || fail 'the dump does not carry both redaction markers'
grep -q '^-- Dump completed on ' <(tail -n 1 "$DUMP") || fail 'the dump lost its closing marker'
dump_name=${DUMP##*/}
assert_name() { python3 -I -c 'import re,sys; sys.exit(0 if re.fullmatch(r"axioma_office-[0-9]{8}T[0-9]{6}Z\.sql", sys.argv[1]) else 1)' "$dump_name"; }
assert_name || fail "unexpected dump name: $dump_name"
[[ $(ls -A "$TEMP/out" | sort | tr '\n' ' ') == "$dump_name $dump_name.sha256 receipt.json " ]] || fail 'the output directory holds files that do not belong to the backup'

# A backup of a server that is not the declared one is refused before anything is written.
printf 'OFFICE_DB_SERVER_ID=%s\n' "$((SERVER_ID + 1))" > "$TEMP/other.env"
install -d -o root -g root -m 0700 "$TEMP/other-out"
if python3 -I "$BACKUP" --output-dir "$TEMP/other-out" --container "$CONTAINER" --compose-env "$TEMP/other.env" \
  > "$TEMP/other-stdout" 2> "$TEMP/other-stderr"; then
  fail 'the backup accepted a server whose identity differs from the declared one'
fi
grep -q '^office backup refused: server identity differs' "$TEMP/other-stderr" || fail 'the refusal did not name the identity difference'
[[ -z $(ls -A "$TEMP/other-out") && ! -s "$TEMP/other-stdout" ]] || fail 'the refused backup wrote something'

docker rm -f "$CONTAINER" >/dev/null
[[ -z $(docker ps -aq --filter name=axioma-office-restore-test) ]] || fail 'a restore test container was left behind'
cat "$TEMP/stdout"
echo 'disposable office database backup drill passed'
