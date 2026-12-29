# Fase 0 · Actualizar el par de la Oficina — plan de implementación (jax-platform)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Que la Oficina Virtual pase a un release nuevo del par (jax-platform + JAX) con respaldo previo probado, migración, re-aprovisionamiento y vuelta atrás definida. Hoy el instalador rechaza cualquier release distinto.

**Architecture:** Un activador root propio de la Oficina, gemelo del clásico (`ops/migration/activate-platform-pair-release.sh`), que escribe el diario `axioma.pair-activation/v1` que el lanzador de la Oficina ya exige (`ops/virtualoffice/office-pair-exec.py:57-77`). Reutiliza sin cambiarlos la unidad de migración, el aprovisionador y los instaladores de los trabajadores; al instalador del par se le añade `--stage-only` y al instalador base una fase `upgrade`. Antes de parar nada: respaldo con restauración probada. Cada actualización se ensaya ida y vuelta en un clon antes de tocar producción.

**Tech Stack:** bash y python3 estándar (sin dependencias nuevas), systemd, Docker (`mariadb:12.3.3`), pytest (las pruebas de este plan no necesitan base de datos; las de punta a punta piden `sudo -n` y se saltan si no hay).

**Spec:** `docs/superpowers/specs/2026-12-27-admin-general-oficina-design.md` (§13 fase 0; §4.4 brechas; §9.3 qué se puede revertir sin restaurar).

## Global Constraints

- Rutas fijas: `ROOT=/opt/axioma-office-pair`, `SELECTION=/etc/axioma-office/platform-pair-selection.json`, `SOURCE_ROOT=/opt/jax-platform-pair/releases`, `STATE_ROOT=/etc/axioma-office`, identidad de la base en `/etc/axioma-office/mariadb/compose.env` (`OFFICE_DB_SERVER_ID`).
- El diario `ROOT/activation-journal.json` tiene schema `axioma.pair-activation/v1` y **exactamente** las claves `schema,state,previous_selection_b64,previous_current,target_release,target_manifest_sha256,target_selection_sha256`; `state` solo `PRE_DDL` o `DDL_STARTED`. Con más o menos claves el lanzador muere; con `PRE_DDL` ningún proceso de la Oficina arranca.
- Archivo de selección: `root:root 0644`, exactamente 4 claves, bytes `json.dumps(..., separators=(',',':')) + '\n'`.
- El lanzador retiene `LOCK_SH` de `ROOT/.runtime.lock` toda su vida: `LOCK_EX` solo se toma con las unidades paradas y con espera limitada.
- Migrador: se vuelve a correr con `systemctl stop axioma-office-migrate.service` y luego `start`; éxito = `ActiveState=active`, `SubState=exited`, `MainPID=0`, `Result=success`. Nunca se invoca su módulo a mano en producción.
- Aprovisionador de la Oficina: `--env /etc/axioma-office/deployment.env --state-root /etc/axioma-office --admin-transport /usr/local/libexec/axioma-office-mariadb-admin --skip-os-identities --measured-grantee-host HOST`.
- Salud medida el 28-dic contra `172.16.20.5:8081`: `GET /api/apariencia` → 200; `GET /api/health` → 404 (no usar); `GET /api/virtual-office/session` sin credenciales → 401. `OFFICE_BACKEND_BIND` y `OFFICE_BACKEND_PORT` se leen de `/etc/axioma-office/runtime.env`.
- `axioma-office-delivery.service` tiene `Requires=axioma-office-migrate.service` y su temporizador dispara cada 30 s: el activador para **primero** el temporizador, o la unidad de migración arrancará sola en plena ventana.
- Volcado de la base: contenedor `axioma-office-mariadb`, contraseña raíz solo dentro del contenedor (`MYSQL_PWD="$(cat /run/secrets/office_mariadb_root_password)"`), nunca en argumentos, registros ni salidas. Redactor idéntico al de `claude-skills/bin/backup-hall9000.sh`: `\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}` → `<HASH-REDACTADO-EN-EL-BACKUP>`.
- El activador no ejecuta Git ni código del release: solo los instaladores ya auditados, tomados de `--source` (copia exacta root del SHA revisado).
- `ops/migration/activate-platform-pair-release.sh` no se modifica (lo fijan `backend/tests/test_platform_pair_activation_contract.py:15-24`). El runbook de la Oficina no puede instruir correr los literales `sudo /usr/local/libexec/activate-platform-pair-release.sh` ni `sudo /usr/local/libexec/bootstrap-pair-predecessor.py` (`backend/tests/test_office_pair_install.py:59-60`); su §3 ya los nombra para prohibirlos, así que la prueba de la sección 5 mira solo esa sección (enmienda del 29-dic: la redacción anterior, «no puede contener», ya era falsa por la §3).
- CI (`.github/workflows/policy.yml`, archivo reservado): con base `PISO_PASSED = 3987` y `MAX_SKIPS = 1`; sin base `JAX_CI_MIN_PASSED: "2446"`; Vitest exacto 1581 (este plan no toca frontend).
- En comentarios de código escribir «OP 531» (sin almohadilla: el escáner de contraste lee `#NNN` como color). Comentarios en inglés, como el resto de `ops/`; runbook en español. Commits con `Co-Authored-By: GLM <noreply@z.ai>`.
- Rama `admin-general-oficina`, worktree `~/wt/oficina-admin`. El checkout `~/jax-platform` está en otra rama: no tocarlo.

## Review Focus

1. Corte de luz tras publicar la selección y antes de `DDL_STARTED`: al volver atrás, el activador devuelve la selección anterior, y mientras tanto ningún proceso de la Oficina puede arrancar. → Tarea 4, pruebas 2 y 3.
2. El migrador falla a mitad (DDL ya confirmado): la Oficina queda abajo, el diario se queda en `DDL_STARTED`, reintentar con otro release se niega, y la vuelta atrás no pierde el diario (lo aparta y lo conserva) ni arranca nada hasta que el release anterior está sano. → Tarea 4, pruebas 4, 5, 6 y 7.
3. El volcado trae un hash de contraseña con un prefijo poco común (`$2y$`): el respaldo se niega y no escribe el archivo. → Tarea 1, pruebas 2, 3 y 4.
4. El contenedor de prueba de restauración no se puede quitar: salida distinta de cero con el nombre del contenedor en el error; nunca queda corriendo en silencio. → Tarea 1, pruebas 6 y 8.
5. Un par construido con predecesores equivocados: se rechaza antes de parar nada. → Tarea 4, prueba 8.

---

### Task 1: Respaldo de la base con restauración probada

**Files:**
- Create: `ops/virtualoffice/office-db-backup.py`
- Create: `ops/virtualoffice/tests/office-db-backup-disposable.sh`
- Test: `backend/tests/test_office_db_backup.py`

**Interfaces:**
- Produce: guion root `axioma-office-db-backup --output-dir DIR [--container NOMBRE] [--compose-env ARCHIVO] [--image IMAGEN]` → salida 0 y **una línea JSON** en stdout con las claves `dump, sha256, bytes, tables, routines, triggers, restore_test, server_id, finished_at`; el mismo JSON queda en `DIR/receipt.json`. Cualquier otro caso: salida 1, mensaje `office backup refused: <motivo>` en stderr y **ningún archivo escrito en DIR**.
- Consumes (Tarea 4): el activador lo invoca con `--output-dir /srv/jax-data/respaldo-oficina/pre-upgrade/<UTC>-<sha8>`.

- [ ] **Step 1: Write the failing tests** en `backend/tests/test_office_db_backup.py`. Cargar el módulo con `importlib.util.spec_from_file_location` (patrón de `test_office_pair_install.py:104-106`). Fixtures: `fake_docker` escribe un guion python en `tmp_path/bin/docker` que registra cada `sys.argv[1:]` en un registro y responde según el subcomando, guionado por atributos: `dump_bytes`, `live_before`, `live_after`, `restored`, `server_id`, `import_fails`, `leftover_after_rm`; expone `calls() -> list[list[str]]`. `rig` aplica `monkeypatch` de `module.DOCKER`, `module.COMPOSE_ENV` (un temporal con `OFFICE_DB_SERVER_ID=771`), `module.OWNER = (os.getuid(), os.getgid())` (el directorio temporal no es de root), `module.os.geteuid -> 0`, fija `fake_docker.server_id = "771"` y crea `out` (`tmp_path/"out"`, modo `0700`). Por defecto el falso devuelve un volcado completo (termina en `-- Dump completed on …`) y los tres diccionarios de conteos iguales.

```python
def test_dump_command_never_puts_the_password_in_argv(rig):
    rig.module.dump(rig.module.CONTAINER)
    command = " ".join(rig.fake.calls()[0])
    assert "mariadb-dump" in command and "-uroot" in command
    assert "/run/secrets/office_mariadb_root_password" in command
    assert "--password" not in command and " -p" not in command

def test_redaction_leaves_no_bcrypt_hash(rig):
    m = rig.module
    data = b"a $2b$12$" + b"a" * 53 + b" b $2y$31$" + b"." * 53 + b" c $2a$04$" + b"/" * 53
    clean, remaining = m.redact(data)
    assert remaining == 0 and m.HASH.search(clean) is None and clean.count(m.REDACTED) == 3

def test_truncated_dump_is_refused(rig):
    rig.fake.dump_bytes = b"CREATE TABLE t (i INT);\n"
    with pytest.raises(rig.module.BackupError, match="dump is incomplete"):
        rig.module.main(["--output-dir", str(rig.out)])
    assert list(rig.out.iterdir()) == []

def test_hash_that_survives_redaction_fails_closed(rig, monkeypatch):
    monkeypatch.setattr(rig.module, "redact", lambda data: (data, 1))
    with pytest.raises(rig.module.BackupError, match="password hash was not redacted"):
        rig.module.main(["--output-dir", str(rig.out)])
    assert list(rig.out.iterdir()) == []

def test_restore_requires_every_count_within_live_bounds(rig):
    rig.fake.live_before = {"table:jax_users": 5, "table:facts": 10, "routines": 7, "triggers": 54}
    rig.fake.live_after = {"table:jax_users": 6, "table:facts": 10, "routines": 7, "triggers": 54}
    rig.fake.restored = {"table:jax_users": 4, "table:facts": 10, "routines": 7, "triggers": 54}
    with pytest.raises(rig.module.BackupError, match="table:jax_users"):
        rig.module.main(["--output-dir", str(rig.out)])
    rig.fake.restored = {"table:jax_users": 5, "table:facts": 10, "routines": 7, "triggers": 54}
    assert rig.module.main(["--output-dir", str(rig.out)]) == 0

def test_restore_container_is_removed_even_when_import_fails(rig):
    rig.fake.import_fails = True
    with pytest.raises(rig.module.BackupError, match="restore test failed"):
        rig.module.restore_test(b"-- Dump completed on x\n")
    assert any("rm" in c and "-f" in c for c in rig.fake.calls())

def test_server_identity_mismatch_is_refused(rig):
    rig.fake.server_id = "772"
    with pytest.raises(rig.module.BackupError, match="server identity differs"):
        rig.module.main(["--output-dir", str(rig.out)])
    assert list(rig.out.iterdir()) == []

def test_restore_container_leftover_is_reported(rig):
    rig.fake.leftover_after_rm = True
    with pytest.raises(rig.module.BackupError, match="axioma-office-restore-test-"):
        rig.module.restore_test(b"-- Dump completed on x\n")

def test_receipt_is_json_with_sha256(rig, capsys):
    rig.fake.live_before = rig.fake.live_after = rig.fake.restored = {"table:jax_users": 5, "routines": 7, "triggers": 54}
    assert rig.module.main(["--output-dir", str(rig.out)]) == 0
    receipt = json.loads((rig.out / "receipt.json").read_text(encoding="utf-8"))
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1]) == receipt
    assert receipt["restore_test"] == "ok" and receipt["server_id"] == 771
    assert receipt["sha256"] == hashlib.sha256(Path(receipt["dump"]).read_bytes()).hexdigest()
    assert Path(receipt["dump"]).stat().st_mode & 0o777 == 0o600
```

- [ ] **Step 2: Run test to verify it fails** — `cd backend && python -m pytest tests/test_office_db_backup.py -q` → ERROR (el módulo no existe).
- [ ] **Step 3: Implement `ops/virtualoffice/office-db-backup.py`** (`#!/usr/bin/python3 -I`, solo stdlib). Constantes `CONTAINER='axioma-office-mariadb'`, `COMPOSE_ENV=Path('/etc/axioma-office/mariadb/compose.env')`, `IMAGE='mariadb:12.3.3'`, `DOCKER='docker'`, `OWNER=(0, 0)`, `HASH=re.compile(rb"\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}")`, `REDACTED=b'<HASH-REDACTADO-EN-EL-BACKUP>'`; `class BackupError(RuntimeError)`. Firmas: `admin(container: str, sql: str) -> str` (SQL por stdin; `docker exec -i <contenedor> sh -ec 'MYSQL_PWD="$(cat /run/secrets/office_mariadb_root_password)" exec mariadb -uroot --batch --skip-column-names'`: la contraseña solo existe dentro del contenedor), `dump(container: str) -> bytes` (misma forma con `mariadb-dump -uroot --single-transaction --quick --routines --triggers --events --hex-blob --default-character-set=utf8mb4 axioma_office`; exige el cierre `-- Dump completed` o lanza `dump is incomplete`), `redact(data: bytes) -> tuple[bytes, int]`, `counts(container: str) -> dict[str, int]` (una clave `table:<nombre>` por tabla base con su `COUNT(*)`, más `routines` y `triggers`), `restore_test(data: bytes, image: str = IMAGE) -> dict[str, int]` (contenedor `axioma-office-restore-test-<pid>-<epoch>` con `--network none`, datadir en tmpfs y contraseña aleatoria entregada por `--env-file` de un temporal 0600; importa en una base `axioma_office`; en `finally` hace `docker rm -f` y comprueba con `docker ps -aq --filter name=^<nombre>$` que ya no existe), `verify_restore(restored: dict, before: dict, after: dict) -> None` (toda clave de `after` presente en `restored` con `before[k] <= restored[k] <= after[k]`; `routines` y `triggers` iguales), `write(data: bytes, output_dir: Path, now: datetime) -> tuple[Path, str]`, `main(argv=None) -> int`. `main`: exige euid 0; `output_dir` existente, sin enlaces en su ruta, dueño `OWNER` y modo `0700`; `@@server_id` igual a `OFFICE_DB_SERVER_ID` (o `server identity differs`); escribe solo al final, cuando la restauración ya pasó (`axioma_office-<UTC YYYYmmddTHHMMSSZ>.sql` en 0600, su `.sha256`, `receipt.json`).
- [ ] **Step 4: Run test to verify it passes** — mismo comando → 9 PASAN.
- [ ] **Step 5: Write the real drill** `ops/virtualoffice/tests/office-db-backup-disposable.sh` (root; salida 77 si no hay `docker`). Levanta un `mariadb:12.3.3` desechable con el secreto montado como en producción (`/run/secrets/office_mariadb_root_password`), `MARIADB_DATABASE=axioma_office` y un `server_id` propio; crea dos tablas con filas y un hash bcrypt; ejecuta el guion con `--container <ese>` y `--compose-env <temporal>`; comprueba `restore_test == "ok"` y el `sha256`; limpieza con `trap`. Verificar una vez en hall9000: `sudo ops/virtualoffice/tests/office-db-backup-disposable.sh` → salida 0.
- [ ] **Step 6: Commit** — `git add ops/virtualoffice/office-db-backup.py ops/virtualoffice/tests/office-db-backup-disposable.sh backend/tests/test_office_db_backup.py && git commit -m "feat(office): respaldo de la base con restauración probada (OP 531)"`

### Task 2: Instalador del par — modo `--stage-only`

**Files:**
- Modify: `ops/virtualoffice/install-office-pair-release.py:81-203`
- Test: `backend/tests/test_office_pair_install.py`

**Interfaces:**
- Produce: `--stage-only` deja el release verificado en `ROOT/releases/<plat>-<jax>` sin leer ni tocar `SELECTION` ni `current`, sin exigir unidades inactivas y sin tomar `.runtime.lock`; imprime `Office pair staged <ruta>` o `Office pair already staged <ruta>`. Si el destino existe y no verifica: `RuntimeError('staged pair differs from reviewed release')`; nunca se sobrescribe.
- Consumes (Tarea 4): el activador lo llama **antes** de parar unidades.

- [ ] **Step 1: Write the failing tests** en `backend/tests/test_office_pair_install.py`. Extraer el cuerpo de la prueba de `:89-148` a un helper `install(tmp_path, monkeypatch, platform_sha, *extra) -> dict` que devuelve `{"root": Path}` (misma técnica: `importlib`, constantes redirigidas a `tmp_path`, atestador sustituto `verify(*args, **kwargs): pass`, `os.geteuid -> 0`, `read_selection` sin dueño). Cuando `extra` trae `--stage-only`, el helper cambia `inactive` por una función que lanza `AssertionError('stage-only must not require inactive units')`: el modo no puede pasar por ahí.

```python
def test_stage_only_adds_a_release_without_touching_selectors(tmp_path, monkeypatch):
    first = install(tmp_path, monkeypatch, "a" * 40)
    (first["root"] / ".runtime.lock").unlink()
    install(tmp_path, monkeypatch, "b" * 40, "--stage-only")
    assert (first["root"] / "releases" / f"{'b'*40}-{'b'*40}").is_dir()
    assert json.loads((first["root"] / "platform-pair-selection.json").read_text())["jax_platform_revision"] == "a" * 40
    assert (first["root"] / "current").resolve().name == f"{'a'*40}-{'b'*40}"

def test_stage_only_is_idempotent(tmp_path, monkeypatch):
    first = install(tmp_path, monkeypatch, "a" * 40)
    install(tmp_path, monkeypatch, "b" * 40, "--stage-only")
    install(tmp_path, monkeypatch, "b" * 40, "--stage-only")
    assert sorted(p.name for p in (first["root"] / "releases").iterdir()) == [f"{'a'*40}-{'b'*40}", f"{'b'*40}-{'b'*40}"]

def test_stage_only_never_overwrites_a_tampered_staged_release(tmp_path, monkeypatch):
    first = install(tmp_path, monkeypatch, "a" * 40)
    install(tmp_path, monkeypatch, "b" * 40, "--stage-only")
    staged = first["root"] / "releases" / f"{'b'*40}-{'b'*40}"
    (staged / "pair-manifest.json").write_text('{"fixture":"tocado"}\n', encoding="utf-8")
    with pytest.raises(RuntimeError, match="staged pair differs"):
        install(tmp_path, monkeypatch, "b" * 40, "--stage-only")
    assert json.loads((staged / "pair-manifest.json").read_text()) == {"fixture": "tocado"}
```

Para el revisor: el atestador sustituto del arnés no mira la carga del release; en producción sí, porque `ROOT/libexec/pair_artifact_readiness.py` verifica el inventario completo contra `build-attestation.json`.

- [ ] **Step 2: Run test to verify it fails** — `cd backend && python -m pytest tests/test_office_pair_install.py -q` → las 3 nuevas FALLAN (`SystemExit: unrecognized arguments: --stage-only`); las previas del archivo PASAN.
- [ ] **Step 3: Implement.** Extraer de `main()` las líneas 134-150 a `stage_release(source: Path, target: Path, attestor, expected_platform_sha: str, expected_jax_sha: str, expected_manifest_sha256: str) -> str`, que devuelve `'staged'` o `'already staged'`, y lanza `staged pair differs from reviewed release` si el destino existe y no pasa las dos comprobaciones que ya hace el instalador (atestiguación y resumen de `pair-manifest.json`); nunca lo sobreescribe ni lo borra. `main()` gana `--stage-only` y, con él, regresa justo después de `stage_release`, sin pasar por `existing_selection_matches()`, `inactive()` ni el candado. El modo normal conserva íntegro el rechazo `Office pair upgrade requires its own migration procedure` (lo fija la prueba de `:129-132`).
- [ ] **Step 4: Run test to verify it passes** → todas PASAN.
- [ ] **Step 5: Commit** — `git commit -am "feat(office): el instalador del par admite preparar un release sin activarlo (OP 531)"`

### Task 3: Instalador base — fase `upgrade` y archivos nuevos

**Files:**
- Modify: `ops/virtualoffice/install-office-base-runtime.sh:15,20,28-41,101-123`
- Modify: `ops/virtualoffice/office-base-artifact-readiness.sh:6,45,73-91`
- Modify: `backend/tests/test_office_pair_install.py:39` (fija la condición vieja del readiness)
- Test: `backend/tests/test_office_base_runtime_upgrade.py`

**Interfaces:**
- Produce: `install-office-base-runtime.sh --source REPO --revision SHA --phase upgrade` instala, con `axioma-office-backend.service` y `axioma-office-migrate.service` inactivas (si no: `stop the Office API and migrator before replacing the runtime`, salida 1), **todos** los archivos no propios de la base que instalan las otras fases, más dos nuevos: `ops/virtualoffice/activate-office-pair-release.sh` → `/usr/local/libexec/axioma-office-pair-activate` (0750) y `ops/virtualoffice/office-db-backup.py` → `/usr/local/libexec/axioma-office-db-backup` (0750); después `systemctl daemon-reload` y readiness `--phase upgrade`. La fase `database` (primera instalación) instala también los dos nuevos. El readiness acepta `upgrade`, comprueba en ella lo mismo que en `services`, y un `check_file` por cada archivo nuevo.
- Consumes (Tarea 4): el activador lo llama con `--source "$SOURCE" --revision "$REVISION" --phase upgrade`.

- [ ] **Step 1: Write the failing tests** en `backend/tests/test_office_base_runtime_upgrade.py`, leyendo los dos guiones como texto:

```python
REPO = Path(__file__).resolve().parents[2]
INSTALLER = REPO / "ops/virtualoffice/install-office-base-runtime.sh"
READINESS = REPO / "ops/virtualoffice/office-base-artifact-readiness.sh"
NEW = {"activate-office-pair-release.sh": "/usr/local/libexec/axioma-office-pair-activate",
       "office-db-backup.py": "/usr/local/libexec/axioma-office-db-backup"}

def test_every_file_readiness_checks_is_archived_by_the_installer():
    readiness, installer = READINESS.read_text(encoding="utf-8"), INSTALLER.read_text(encoding="utf-8")
    for tracked in re.findall(r"^check_file (\S+) ", readiness, re.M):
        assert tracked.endswith("office-base-artifact-readiness.sh") or f"  {tracked} \\\n" in installer

def test_upgrade_and_database_phases_install_the_new_files_with_the_right_mode():
    installer = INSTALLER.read_text(encoding="utf-8")
    assert "(database|migration|services|upgrade)" in installer
    for name, installed in NEW.items():
        pattern = rf'install -o root -g root -m 0750 "\$base/{name}" {installed}$'
        assert len(re.findall(pattern, installer, re.M)) == 2  # once in phase database and once in upgrade

def test_readiness_treats_upgrade_like_services():
    readiness = READINESS.read_text(encoding="utf-8")
    assert "(database|migration|services|upgrade)" in readiness
    assert "$phase == migration || $phase == services || $phase == upgrade" in readiness
    assert "$phase == services || $phase == upgrade" in readiness
    for name, installed in NEW.items():
        assert f"check_file ops/virtualoffice/{name} {installed} root:root:750" in readiness
```

- [ ] **Step 2: Run test to verify it fails** — `cd backend && python -m pytest tests/test_office_base_runtime_upgrade.py tests/test_office_pair_install.py -q` → las 3 nuevas FALLAN; las previas PASAN.
- [ ] **Step 3: Implement.** En el instalador: ampliar el regex de `--phase` y el texto de `usage`; añadir los dos archivos a la lista de `git archive`; añadir la rama `elif [[ $phase == upgrade ]]`, que exige ambas unidades inactivas, ejecuta `/usr/local/libexec/axioma-office-provision-os-users` e instala la lista completa (atestador, lanzador, instalador del par, aprovisionador y sus dos manifiestos, transporte admin, provisionador de identidades, las unidades de migración y de API, los dos archivos nuevos); en la fase `database`, instalar también los dos nuevos. En el readiness: ampliar el regex, añadir los dos `check_file` junto a los existentes (se comprueban en todas las fases, porque `database` también los instala) y extender las dos condiciones como fija la prueba. En `backend/tests/test_office_pair_install.py:39`, la cadena literal pasa a ser `"if [[ $phase == migration || $phase == services || $phase == upgrade ]]; then"`.
- [ ] **Step 4: Run test to verify it passes** — `cd backend && python -m pytest tests/test_office_base_runtime_upgrade.py tests/test_office_pair_install.py -q` → todas PASAN.
- [ ] **Step 5: Commit** — `git add ops/virtualoffice/install-office-base-runtime.sh ops/virtualoffice/office-base-artifact-readiness.sh backend/tests/test_office_pair_install.py backend/tests/test_office_base_runtime_upgrade.py && git commit -m "feat(office): fase upgrade del instalador base (OP 531)"`

**Enmiendas de la controladora (29-dic, tras la entrega y la revisión de la Tarea 3; ya aplicadas en `7de11f22` y `c4a5f37b`):**

- En la tercera prueba del bloque anterior, la aserción `"$phase == services || $phase == upgrade" in readiness` es subcadena de la anterior y no puede fallar. La prueba `test_readiness_inner_condition_includes_upgrade` la fija con su prefijo (`if [[ $phase == services || $phase == upgrade ]]; then`).
- El paso 2 dice «las 3 nuevas FALLAN»: fallan 2. La primera es una invariante entre los dos guiones que ya se cumplía en el estado inicial.
- El paso 3 gana tres requisitos que la revisión halló. (a) El guardián de `upgrade` rehúsa todo `ActiveState` distinto de `inactive` o `failed`, leído con `systemctl show "$unit" -p ActiveState --value`; nunca `is-active --quiet`, que devuelve distinto de cero para `activating` y dejaba pasar el migrador en marcha (es `Type=oneshot`). (b) Pre-vuelo entre el guardián y el primer `install`: los dos archivos de la base instalados (`/etc/axioma-office/mariadb/compose.yml` y `/etc/systemd/system/axioma-office-database.service`) deben ser archivos regulares, `root:root 0644` e idénticos a la copia de `$revision` del staging; si no: `installed Office database files differ from the target release; the database phase is required first`, salida 1, nada reemplazado. Sin él, un release que cambie la base reemplazaba doce archivos y fallaba después, en silencio. (c) `check_file` nombra en stderr el archivo instalado antes de cada `exit 1`.
- El paso 5 usaba `git commit -am`; en este plan todo commit va con rutas explícitas (nunca `-a` ni `-A`).

### Task 4: Activador del par y sus pruebas de punta a punta

**Files:**
- Create: `ops/virtualoffice/activate-office-pair-release.sh`
- Test: `backend/tests/test_office_pair_activation_e2e.py`
- Reference (no modificar): `ops/migration/activate-platform-pair-release.sh:40-222` y `backend/tests/test_platform_pair_activation_e2e.py`

**Interfaces:**
- Produce: guion root. `axioma-office-pair-activate --release DIR --source DIR --revision SHA40 --expected-jax-sha SHA40 --expected-manifest-sha256 SHA64 --previous-manifest-sha256 SHA64 --measured-grantee-host HOST [--worker-wheelhouse DIR] [--skip-workers] [--rollback] [--root DIR]`. `--root` solo con `JAX_OFFICE_PAIR_TEST_MODE=1`, euid 0 y `--root` bajo `/tmp/`. En modo prueba acepta `JAX_OFFICE_PAIR_SYSTEMCTL_BIN`, `JAX_OFFICE_PAIR_HEALTH_BIN`, `JAX_OFFICE_PAIR_PROVISIONER_BIN`, `JAX_OFFICE_PAIR_BACKUP_BIN`, `JAX_OFFICE_PAIR_BASE_INSTALL_BIN`, `JAX_OFFICE_PAIR_PAIR_INSTALL_BIN`, `JAX_OFFICE_PAIR_WORKER_INSTALL_DIR` (directorio con los dos instaladores de trabajadores falsos, bajo sus nombres reales `install-invitation-worker-release.sh` e `install-office-delivery-runtime.sh`), `JAX_OFFICE_PAIR_TEST_LOCK_SECONDS`, `JAX_OFFICE_PAIR_TEST_KILL_AT`.
- Mensajes exactos (stderr): `RECOVERY_REQUIRED: Office migration may have modified the database; rerun the same command to resume or pass --rollback`; `RESTORE_REQUIRED: the previous release cannot run on the migrated schema or privileges; restore the pre-upgrade dump (runbook section 5)`; `release lineage does not descend from current pair`; `service did not stop cleanly: <unidad>`; `migration service did not complete cleanly`; `web service did not become healthy`; `Office session endpoint is not served by the selected release`. Éxito (stdout): `Office pair activated <DIR>` o `Office pair rolled back to <DIR>`.
- Consumes: Tareas 1, 2 y 3.

**Notas de la controladora para esta tarea (29-dic, de las revisiones de las Tareas 2 y 3):**

1. **Si `BASE_INSTALL` sale distinto de cero (paso 9)** — ocurre después de `publish`, con la selección ya en el release destino: el activador reproduce en stderr tal cual lo que dejó el instalador (su guardián, su pre-vuelo y `check_file` nombran la causa), añade una línea de contexto con la fase `upgrade`, el SHA y el código de salida, escribe la línea `RECOVERY_REQUIRED: …` y sale 1 con el diario en `DDL_STARTED` y todo parado. No arranca nada ni invoca el aprovisionador. Prueba nueva (el falso `axioma-office-base-install` obedece `JAX_OFFICE_PAIR_TEST_BASE_INSTALL_FAILS`: escribe `simulated base install failure` en stderr y sale 1); con ella el paso 6 espera 12 pruebas:

   ```python
   def test_failed_base_install_keeps_the_journal_and_names_the_cause(box):
       result = box.activate(JAX_OFFICE_PAIR_TEST_BASE_INSTALL_FAILS="1")
       assert result.returncode == 1 and "RECOVERY_REQUIRED" in result.stderr
       assert "simulated base install failure" in result.stderr
       assert f"base runtime upgrade failed: phase=upgrade revision={'b' * 40} exit=1" in result.stderr
       assert box.journal()["state"] == "DDL_STARTED"
       assert not box.started("axioma-office-backend.service")
       assert not any("provision-db-runtime.sh" in " ".join(c) for c in box.calls())
   ```

2. **De la Tarea 2** — (a) si `PAIR_INSTALL` falla, registrar también la causa encadenada (`__cause__`) de un `staged pair differs from reviewed release`, no solo `str(e)`; (b) si el activador enumera `ROOT/releases`, ignorar `.office-pair.*` (huérfanos de un corte entre `mkdtemp` y `rename`).
3. **Orden** — el readiness que corre al final de `BASE_INSTALL` exige que la selección ya nombre `$revision`: `publish` (paso 8) va antes del paso 9. Al volver atrás, la instantánea de auxiliares repone los archivos anteriores pero no borra los dos nuevos de `/usr/local/libexec` (`axioma-office-pair-activate`, `axioma-office-db-backup`): es inofensivo, porque el readiness repuesto no los mira. Declararlo en un comentario del guion.
4. **Esta tarea cierra el estado transitorio** — desde `7de11f22` la lista de `git archive` del instalador base nombra `ops/virtualoffice/activate-office-pair-release.sh`; hasta que este guion exista, el instalador sale 128 en toda fase antes de instalar nada.
5. **En modo prueba no se toca nada fuera del raíz desechable** (29-dic). Estas pruebas corren en hall9000, donde vive la Oficina de producción: toda ruta real del guion cuelga de `--root` cuando `JAX_OFFICE_PAIR_TEST_MODE=1` — el raíz del par, `/etc/axioma-office` (selección incluida), `/srv/jax-data/respaldo-oficina`, `SOURCE_ROOT`, `/opt/axioma-office-dedicated-delivery`, `/usr/local/libexec/axioma-office-*`, la instantánea de auxiliares y los archivos `axioma-office-*` de `/etc/systemd/system` —, y solo se escribe bajo `--root`, en el temporal de prueba y en la ruta de respaldo que fija el arnés. Prueba nueva (la 13.ª): el arnés toma, antes y después de una activación y de una vuelta atrás, una foto no recursiva de las entradas reales que el guion podría tocar (nombre, tamaño y mtime de cada entrada de `/opt/axioma-office-pair` salvo `releases/`, de `/etc/axioma-office`, de `/srv/jax-data/respaldo-oficina`, de `/usr/local/libexec/axioma-office-*`, de `/opt/axioma-office-dedicated-delivery*` y de `/etc/systemd/system/axioma-office-*`), más el contenido de la selección real y el destino de `current`; las dos fotos deben ser idénticas. La foto es de solo lectura (`sudo -n find <dir> -maxdepth 1 -printf '%p %s %T@\n'`, ordenado); una entrada que no se pueda leer se nombra en la prueba en vez de saltarse en silencio. La foto incluye también `systemctl show axioma-office-backend.service -p ActiveState -p MainPID` (sin `sudo`, solo lectura): el backend de producción debe seguir igual antes y después.
6. **Toda llamada a `systemctl` pasa por una sola variable** (29-dic; observación de la re-revisión de la Tarea 3: `axioma-office-delivery.timer` dispara cada 30 s y su servicio tiene `Requires=axioma-office-migrate.service`, así que algo rearranca el migrador cada 30 s mientras no se pare el temporizador). El guion no invoca nunca `systemctl` a secas: siempre `"$SYSTEMCTL"` (el real por defecto; el falso por `JAX_OFFICE_PAIR_SYSTEMCTL_BIN` en modo prueba), también en la vuelta atrás, en los `trap` y en la toma de instantáneas de estado. Prueba estática (la 14.ª): fuera de comentarios, la palabra `systemctl` solo aparece en la línea que define esa variable. Con ella el paso 6 espera 14 pruebas.

- [ ] **Step 1: Write the failing tests** en `backend/tests/test_office_pair_activation_e2e.py`, con el arnés del e2e clásico: `skipif(not _sudo_available())`; raíz desechable bajo `/tmp` con dueño root (limpieza en el finalizador) que contiene el release A activo (selección y `current`) y el release B destino con `release-lineage.json` correcta; un atestador sustituto en `<root>/libexec/pair_artifact_readiness.py` que sale 0 (el real rechaza `/tmp`); falsos `systemctl`, `health` (recibe la URL como último argumento, como `curl`), `axioma-office-db-runtime/provision-db-runtime.sh`, `axioma-office-db-backup`, `axioma-office-base-install`, `axioma-office-pair-install` y los dos instaladores de trabajadores, que registran cada llamada (lista de argumentos) en `$JAX_OFFICE_PAIR_TEST_CALLS` y obedecen `JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS`, `JAX_OFFICE_PAIR_TEST_PROVISION_FAILS`, `JAX_OFFICE_PAIR_TEST_BACKUP_FAILS` y `JAX_OFFICE_PAIR_TEST_SWITCH_PID`. Fixture `box` (finalizador con `sudo -n rm -rf` del raíz) con `root`, `activate(*, extra=(), release="b", lineage="ok", **env) -> subprocess.CompletedProcess` (corre `sudo -n env JAX_OFFICE_PAIR_TEST_MODE=1 JAX_OFFICE_PAIR_TEST_CALLS=<registro> … <falsos por sus variables> <guion> --root <root> --release <B> --source <tmp> --revision <b*40> --expected-jax-sha <b*40> --expected-manifest-sha256 <d_B> --previous-manifest-sha256 <d_A> --measured-grantee-host 127.0.0.1 --skip-workers`; `lineage="wrong"` escribe predecesores que no son el par instalado; `release="c"` apunta a un tercer release preparado en el raíz), `calls() -> list[list[str]]`, `reset_calls()`, `journal() -> dict`, `journal_exists() -> bool`, `selection() -> dict`, `started(unit) -> bool` y `stopped_anything() -> bool`. El raíz de prueba trae `runtime.env` con `OFFICE_BACKEND_BIND=127.0.0.1` y `OFFICE_BACKEND_PORT=8081` (puerto libre) y `deployment.env` vacío. El `systemctl` falso, al recibir `start axioma-office-backend.service`, arranca `env JAX_REPO_PATH=<destino instalado>/jax sleep 5 &` y devuelve ese PID como `MainPID` mientras la unidad esté activa (técnica del e2e clásico, `test_platform_pair_activation_e2e.py:109-124`); con `SWITCH_PID` lo cambia por el de otro `sleep` con `JAX_REPO_PATH=other` durante la sonda. El falso `health` imprime `200` o `401` según la URL.

```python
def test_activation_orders_stop_journal_migrate_provision_start_health(box):
    result = box.activate()
    assert result.returncode == 0 and "Office pair activated" in result.stdout
    names = [f"{c[1]} {c[2]}" for c in box.calls() if c[0].endswith("systemctl") and c[1] in ("stop", "start")]
    assert names.index("stop axioma-office-delivery.timer") < names.index("stop axioma-office-backend.service") < names.index("stop axioma-office-migrate.service")
    assert names.index("start axioma-office-migrate.service") < names.index("start axioma-office-backend.service")
    assert sum("provision-db-runtime.sh" in " ".join(c) for c in box.calls()) == 1
    assert any(c[0].endswith("health") and c[-1].endswith("/api/apariencia") for c in box.calls())
    assert any(c[0].endswith("health") and c[-1].endswith("/api/virtual-office/session") for c in box.calls())
    assert not box.journal_exists()

def test_kill_after_publish_then_rollback_restores_the_previous_release(box):
    killed = box.activate(JAX_OFFICE_PAIR_TEST_KILL_AT="after_publish")
    assert killed.returncode != 0
    assert box.journal()["state"] == "PRE_DDL"
    result = box.activate(extra=["--rollback"])
    assert result.returncode == 0 and "Office pair rolled back" in result.stdout
    assert box.selection()["jax_platform_revision"] == "a" * 40 and not box.journal_exists()

def test_failed_migration_keeps_the_journal_and_leaves_everything_stopped(box):
    result = box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1")
    assert result.returncode == 1
    assert "migration service did not complete cleanly" in result.stderr and "RECOVERY_REQUIRED" in result.stderr
    assert box.journal()["state"] == "DDL_STARTED"
    assert not box.started("axioma-office-backend.service")
    assert not any("provision-db-runtime.sh" in " ".join(c) for c in box.calls())

def test_rerun_after_a_failed_migration_resumes_without_repeating_publish(box):
    box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1")
    box.reset_calls()
    assert box.activate().returncode == 0 and not box.journal_exists()
    assert not any("office-db-backup" in " ".join(c) or "axioma-office-pair-install" in " ".join(c) for c in box.calls())

def test_resume_with_a_different_release_is_refused(box):
    box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1")
    box.reset_calls()
    result = box.activate(release="c")
    assert result.returncode == 1 and "RECOVERY_REQUIRED" in result.stderr and box.calls() == []

def test_rollback_when_the_previous_migrator_rejects_the_schema_reports_restore_required(box):
    box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1")
    result = box.activate(extra=["--rollback"], JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1")
    assert result.returncode == 1 and "RESTORE_REQUIRED" in result.stderr and "pre-upgrade" in result.stderr
    assert not box.started("axioma-office-backend.service")
    assert box.journal()["state"] == "DDL_STARTED" and not list(box.root.glob("activation-journal.rolled-back-*.json"))

def test_rollback_when_the_previous_provisioner_rejects_the_privileges_reports_restore_required(box):
    box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1")
    result = box.activate(extra=["--rollback"], JAX_OFFICE_PAIR_TEST_PROVISION_FAILS="1")
    assert result.returncode == 1 and "RESTORE_REQUIRED" in result.stderr
    assert not box.started("axioma-office-backend.service")
    assert box.journal()["state"] == "DDL_STARTED"

def test_lineage_mismatch_is_refused_before_stopping_anything(box):
    result = box.activate(lineage="wrong")
    assert result.returncode == 1 and "release lineage does not descend from current pair" in result.stderr
    assert not box.stopped_anything()

def test_backup_failure_refuses_before_stopping_anything(box):
    result = box.activate(JAX_OFFICE_PAIR_TEST_BACKUP_FAILS="1")
    assert result.returncode == 1 and not box.stopped_anything() and not box.journal_exists()

def test_health_rejects_a_process_that_is_not_the_selected_service(box):
    result = box.activate(JAX_OFFICE_PAIR_TEST_SWITCH_PID="1")
    assert result.returncode == 1 and "web service" in result.stderr

def test_activation_scrubs_the_environment(box):
    result = box.activate(PATH="/attacker", BASH_ENV="/attacker/env", LD_PRELOAD="/attacker.so", PYTHONPATH="/attacker")
    assert result.returncode == 0
```

- [ ] **Step 2: Run test to verify it fails** — `cd backend && python -m pytest tests/test_office_pair_activation_e2e.py -q` → FALLAN (el guion no existe).
- [ ] **Step 3: Implement `transaction()`** — copia del clásico (`:40-129`) con cuatro diferencias: (a) el diario y la selección nombran siempre el **destino instalado** `ROOT/releases/<plataforma>-<jax>`, nunca la ruta de origen de `--release`, porque el lanzador exige `release.parent == ROOT/releases`; (b) acción nueva `restore-previous` (escribe la selección anterior desde `previous_selection_b64` y el enlace `current`, sin tocar el diario); (c) acción nueva `set-aside <etiqueta>` (mueve el diario a `ROOT/activation-journal.rolled-back-<etiqueta>.json`); (d) puntos de muerte `JAX_OFFICE_PAIR_TEST_KILL_AT` en `after_selection`, `after_current` y `after_publish`. En la cabecera del guion, un comentario de tres líneas que nombre al clásico como su gemelo y explique que se duplica a propósito porque el de JAX es la ruta de activación de producción y este plan no lo toca.
- [ ] **Step 4: Implement la secuencia de activación**, en este orden:
  1. Argumentos, raíz, formatos (`SHA40`, `SHA64`, `MEASURED_HOST` no vacío); `#!/bin/bash -p`; `PATH=/usr/sbin:/usr/bin:/sbin:/bin`; ganchos de modo prueba (con `--root`, `deployment.env` y `runtime.env` se leen de ese raíz); `PROVISIONER`, `BASE_INSTALL`, `BACKUP`, `PAIR_INSTALL`, los instaladores de trabajadores y `deployment.env` existen, no son enlaces y son `root:root` (`600` el env; `750` o `755` los guiones).
  2. Candado de activación `ROOT/.activation.lock` (`flock -x -w "$LOCK_WAIT"`; exclusivo, como el clásico), creado `root:root 0644` si falta.
  3. `transaction inspect`: diario `DDL_STARTED` con otro destino → `RECOVERY_REQUIRED`, salida 1; con este destino → `resume=1`.
  4. Verificar el release: bajo `SOURCE_ROOT/releases`, no enlace, resumen del manifiesto igual a `--expected-manifest-sha256`, atestiguado por `ROOT/libexec/pair_artifact_readiness.py`.
  5. Si **no** `resume`, antes de parar nada: selección actual válida y resumen de su manifiesto igual a `--previous-manifest-sha256`; si ya es el destino, salir 0; linaje (`release-lineage.json` igual a los dos SHA del par instalado, o `release lineage does not descend from current pair`); `PAIR_INSTALL --stage-only …`; `install -d -o root -g root -m 0700 /srv/jax-data/respaldo-oficina/pre-upgrade/<UTC>-<sha8>` y `BACKUP --output-dir` ahí.
  6. Parar, en este orden y exigiendo `inactive`/`dead`/`MainPID=0`/`Result=success` en cada una: `axioma-office-delivery.timer` (recordando si estaba activo) y su `.service` si corría, `axioma-office-backend.service`, `axioma-office-migrate.service`.
  7. Candado exclusivo de `ROOT/.runtime.lock` (`flock -x -w`). Si el diario estaba en `PRE_DDL`: `transaction recover` y comprobar que el predecesor vuelve a tener `--previous-manifest-sha256`.
  8. Si no `resume`: repetir el linaje bajo candado; `prepare`; `publish`; `ddl`. Soltar el candado de runtime.
  9. Guardar la instantánea de auxiliares (`tar` + `.sha256` en `ROOT/helper-snapshots/<manifest>.tar`) de `/usr/local/libexec/axioma-office-*`, `/usr/local/libexec/axioma-office-db-runtime/`, `ROOT/libexec/` y `/etc/systemd/system/axioma-office-{backend,migrate}.service`; después `BASE_INSTALL --source "$SOURCE" --revision "$REVISION" --phase upgrade`; si sale distinto de cero, la línea `base runtime upgrade failed: phase=upgrade revision=<REVISION> exit=<código>` y después la de `RECOVERY_REQUIRED`.
  10. `systemctl start axioma-office-migrate.service` y comprobar `active`/`exited`/`0`/`success`; si no, escribir `migration service did not complete cleanly` y la línea de `RECOVERY_REQUIRED`, salir 1 (nada más se toca).
  11. `PROVISIONER` con la invocación fija de la Oficina.
  12. Salvo `--skip-workers`: `"$SOURCE/ops/virtualoffice/install-invitation-worker-release.sh" --release /opt/axioma-office-dedicated-delivery --revision "$REVISION" --wheelhouse "$WHEELHOUSE" --lock "$SOURCE/ops/virtualoffice/worker-requirements.lock"` y `"$SOURCE/ops/virtualoffice/install-office-delivery-runtime.sh" --source "$SOURCE" --revision "$REVISION"`.
  13. `systemctl start axioma-office-backend.service`; bucle de salud del clásico (`:190-208`: 10 s, unidad y `MainPID` re-comprobados antes y después de cada sonda) contra `http://$BIND:$PORT/api/apariencia`; la sonda se lanza como `curl --silent --output /dev/null --write-out '%{http_code}' --max-time 1 URL` y se compara el código impreso: `200` en `/api/apariencia`, `401` en `/api/virtual-office/session` (o `Office session endpoint is not served by the selected release`); comprobación de arranque del clásico (`:209-221`) con `JAX_REPO_PATH=<release>/jax`.
  14. Si el temporizador de correo estaba activo: `"$SOURCE/ops/virtualoffice/enable-office-delivery-timer.sh" --source "$SOURCE" --revision "$REVISION"`; si falla, escribir `WARNING: delivery timer left disabled; rerun enable-office-delivery-timer.sh after fixing its preflight` y seguir.
  15. `transaction complete`; imprimir `Office pair activated <DIR>` y la ruta del recibo del respaldo.
- [ ] **Step 5: Implement `--rollback`**: pasos 1 a 3; el paso 4 (verificación y atestación del release de origen) no se ejecuta en la vuelta atrás: el diario ya fija el destino instalado y su resumen, y una atestación fallida del release que se abandona no debe bloquearla. Sin diario, salir 0 con `nothing to roll back`; exigir que `target_release` del diario sea `--release`; parar como en el paso 6; candado de runtime. Diario en `PRE_DDL`: `recover`, arrancar el backend con su comprobación de salud, salir 0. Diario en `DDL_STARTED`, en este orden: `restore-previous` (la selección vuelve al release anterior mientras el diario aún nombra al nuevo: en ese intervalo el lanzador rechaza arrancar cualquiera de los dos). **El diario se aparta solo en las dos ventanas en que el lanzador tiene que arrancar algo** —el lanzador, con diario presente, exige que coincida exactamente con la selección (`office-pair-exec.py:66-77`)—: antes de cada ventana se mueve a `ROOT/activation-journal.rollbacking.json` (nombre fijo) y en cuanto termina vuelve a `activation-journal.json`; fuera de esas ventanas el diario está presente y el lanzador no arranca nada. **Ventana 1:** `stop` y luego `start` de la unidad de migración (el migrador **anterior** vuelve a sellar); si falla: `RESTORE_REQUIRED`, listar en stderr las tres rutas `pre-upgrade/*/receipt.json` más recientes, salir 1 con todo parado y **el diario en su sitio** (`DDL_STARTED`). Si pasa: restaurar la instantánea de auxiliares (comprobando su resumen) y `systemctl daemon-reload`; `PROVISIONER`; si falla: `RESTORE_REQUIRED` y salir 1 igual. Después: reponer el release anterior del trabajador desde `/opt/axioma-office-dedicated-delivery.previous.<ts>` más reciente si existe y nombrar a esta revisión (si no, el que hay no se toca). **Ventana 2:** arrancar el backend y comprobar salud. Después `enable-office-delivery-timer.sh` si el temporizador estaba activo y, **al final**, `set-aside <UTC>` (el diario pasa a `ROOT/activation-journal.rolled-back-<UTC>.json`, que se conserva como registro); imprimir `Office pair rolled back to <DIR>`. Toda salida antes de ese final —fallo, señal o `exit` por `set -e`— deja el diario en `activation-journal.json`; el `trap` de salida devuelve `rollbacking` a su sitio si la muerte sorprendió dentro de una ventana sin señal atrapable. Repetir `--rollback` rehace el camino con pasos idempotentes: es lo que hace el operador después de restaurar el volcado tras un `RESTORE_REQUIRED`. Al empezar, `--rollback` sin diario pero con `activation-journal.rollbacking.json` lo devuelve a `activation-journal.json` y sigue; una activación hacia delante con ese archivo presente se niega con `a rollback was interrupted; rerun with --rollback`, sin parar nada.
- [ ] **Step 6: Run test to verify it passes** — el comando del paso 2 → 14 PASAN en hall9000 (saltadas donde no haya `sudo -n`), sin relajar ninguna comprobación: los ganchos solo existen bajo `JAX_OFFICE_PAIR_TEST_MODE=1` con raíz bajo `/tmp/`.
- [ ] **Step 7: Commit** — `git add ops/virtualoffice/activate-office-pair-release.sh backend/tests/test_office_pair_activation_e2e.py && git commit -m "feat(office): activador del par con diario, reanudación y vuelta atrás (OP 531)"`

**Rondas de corrección de la controladora (29-dic, tras la revisión de la Tarea 4 sobre `3878d305`):** el guion se queda en `#!/bin/bash -p` (no importa funciones del entorno ni lee `BASH_ENV`; las funciones exportadas podrían sombrear `stat`, `find`, `cp`, `tar`, `sha256sum` o `sleep`), sin líneas sueltas al final y cerrado con un solo salto de línea.

1. **Cerrojo de activación exclusivo** (hallazgo importante del revisor; `flock -s` dejaba entrar a dos activadores a la vez y el comentario del guion decía lo contrario): `take_file_lock "$ROOT/.activation.lock" 644 9 exclusive activation`; `LOCK_WAIT` son 30 s y en modo prueba lo fija `JAX_OFFICE_PAIR_TEST_LOCK_SECONDS`. Prueba nueva: con otro proceso sujetando ese cerrojo en exclusivo, una activación sale 1 con `activation lock timeout` antes de parar nada y sin diario.
2. **Línea de contexto del fallo de `BASE_INSTALL`** completa: `base runtime upgrade failed: phase=upgrade revision=<REVISION> exit=<código>`, antes de la línea `RECOVERY_REQUIRED`; la prueba de la nota 1 exige las tres cosas.
3. **Vuelta atrás reanudable** (paso 5, reescrito arriba; el orden anterior dejaba al operador sin camino probado tras un `RESTORE_REQUIRED` y ante cualquier fallo posterior a `set-aside`). Pruebas: las dos de `RESTORE_REQUIRED` afirman el diario en `DDL_STARTED`; una repetición con los falsos sanos completa la vuelta atrás (selección anterior, diario pasado a `rolled-back-<UTC>`, backend arrancado, sin `rollbacking`); un fallo después del migrador anterior (por ejemplo, el instalador del trabajador) deja el diario en su sitio y una repetición completa; punto de muerte nuevo `during_previous_migration` (justo después de devolver el `systemctl start` del migrador anterior, con el diario bajo `rollbacking`): una activación hacia delante se niega con `a rollback was interrupted; rerun with --rollback` sin llamar a nada, y `--rollback` completa.
4. **Fallo del gestor de unidades con su protocolo**: si `systemctl show` falla, la salida es la misma que la de una parada fallida (`RECOVERY_REQUIRED` incluida cuando el diario está en `DDL_STARTED`), nunca un `exit 1` mudo.
5. **Guía sin diario**: `stopped_fail` solo propone `--rollback` cuando hay diario; sin diario, `the Office services are stopped; rerun this command`.
6. **`save_helpers`**: `sync -f` fallido hace fallar la función.
7. **`runtime.env` con la regla del lanzador** (`office-pair-exec.py:32-34`): una línea sin `=` o una clave repetida se rechazan antes de parar nada.
8. **Recibo previo más antiguo por revisión** — **revertida (29-dic, ítem 14; M1 de la auditoría de escalón 3, `audit-esc3-d36030d8.md`)**. Decidía que `receipt_of_revision` devolviera el más antiguo, por si el más reciente era de la base ya migrada. Esa razón no se sostiene: el respaldo solo se toma en una activación fresca, antes de que esa activación toque la base, y la reanudación no lo repite, así que el más reciente de la revisión es siempre el de la activación en curso —la base sobre la que el release anterior estaba sirviendo justo antes— y nunca es peor que el más antiguo; tras una vuelta atrás y un nuevo intento, el más antiguo perdía todo lo escrito mientras tanto. Ahora devuelve el **más reciente**, igual que los bloques Medir y Restaurar del runbook (`found[-1]`), con la prueba de punta a punta volteada y una textual nueva.
9. **Arnés**: la fixture `box` falla en vez de saltarse si el temporal de pytest no cuelga de `/tmp`; `_photo()` nombra las entradas que no puede leer en vez de devolver vacío.
10. **Cabecera**: el comentario sobre la duplicación de `transaction()` son tres líneas y solo afirma diferencias que el clásico no tiene (el clásico también restaura la selección desde los bytes guardados y deriva el enlace de ellos).

Diferidos a la revisión final de rama (menores del revisor): el atajo «ya activa» no imprime la línea del recibo; el gancho del directorio de trabajadores se valida como `SYSTEMCTL` y `HEALTH`; una muerte violenta dentro de `save_helpers` deja un `helper-snapshots/.new.*` inofensivo; semántica real de `systemctl` (la ejercita el ensayo de la Tarea 6).

**Enmienda de la revisión final de rama (29-dic):** (a) **T4-1, cerrojos con protocolo.** `take_file_lock` no sale por su cuenta: toda negativa de un cerrojo (tiempo agotado, cerrojo inseguro, archivo no creado) pasa por la función de protocolo en vigor. La segunda toma —el cerrojo de runtime, después de la parada— por `services_down_fail`: causa, `RECOVERY_REQUIRED` con el diario en `DDL_STARTED` y la línea de los servicios detenidos; antes imprimía una sola línea y la Oficina quedaba parada sin vuelta. La primera, antes de parar nada, por `nothing_stopped_fail`: causa y `nothing was stopped by this run`, porque esta corrida no detuvo nada y quien sujeta el cerrojo de activación es otra corrida de este mismo guion aún en marcha. Cada toma nombra a quien la sujeta: solo este guion toma el de activación; el de runtime lo presta el lanzador, compartido, a cada proceso que arranca mientras vive. Pruebas: otro proceso sujeta `ROOT/.runtime.lock` tras la parada (con `flock` compartido, como el lanzador) → las tres líneas, ningún paso después del cerrojo, y la reanudación termina cuando lo suelta; el cerrojo de runtime en `0600` → las tres líneas y la reanudación tras repararlo; la prueba del cerrojo de activación fija su texto. (b) **T4-2, la reanudación atada a la selección.** Una reanudación (diario en `DDL_STARTED`) exige, antes de parar nada, que la selección nombre `TARGET` con `EXPECTED`: una reanudación nunca vuelve a publicar, y solo la vuelta atrás (`restore-previous`) repone la selección al release anterior. Si no coincide —la vuelta atrás la repuso y falló después, la selección no se lee o el release del diario no está en su sitio—, salida 1 con la causa y la línea única de toda reanudación que se niega, `RESUME_LINE` (abajo, d). Pruebas: reanudación con la selección en el release anterior y con la selección inservible; ninguna llama a una herramienta, el diario sigue en su sitio y la vuelta atrás completa (y repara la selección). (d) **Ítem 10, de la misma clase que T4-1.** En una reanudación los servicios quedaron detenidos por la activación que se interrumpió, y repetir la misma orden se niega otra vez igual: toda negativa de una reanudación antes de la parada —las de (b), todas las del paso 4 (raíz de releases ausente, release inseguro, resumen del manifiesto distinto, la del atestador) y la del digest predecesor con el diario en `PRE_DDL` o en `DDL_STARTED` sin `--rollback`— termina con una sola línea, `RESUME_LINE`: `the Office services were stopped by the activation that was interrupted and its journal remains; this command refuses again the same way, so the way back is the same command with --rollback`, en lugar de `RECOVERY_REQUIRED`, que mandaría a repetir la orden. **Ítem 11 (29-dic):** la del digest predecesor nombra la vuelta también con el diario en `PRE_DDL`: el diario solo lo escribe el paso 8, después de la parada del paso 6, así que con diario en `PRE_DDL` la activación interrumpida ya había detenido la Oficina (aquí decía que en `PRE_DDL` la causa quedaba sola). La vuelta atrás deja la causa sola siempre. **Ítem 12 (29-dic):** las del paso 4 terminan también con la línea con el diario en `PRE_DDL`. Una sola bandera, `interrupted` —queda un diario de este release y el comando no es la vuelta atrás—, sustituye a `resume` en `journal_predecessor_is` y en `release_refused`: siempre que queda un diario la Oficina la detuvo la activación interrumpida, y `--rollback` es la vuelta también desde `PRE_DDL` (`transaction recover`, paso 7). Pruebas: tres de punta a punta nuevas —manifiesto del release revisado cambiado y atestador que se niega, ambos con el diario en `PRE_DDL` y la misma orden terminando una vez reparado; la vuelta atrás con otro digest en `DDL_STARTED`, sin la línea—. La apertura del descriptor del cerrojo, que mataba el guion con una línea propia del shell, pasa también por el protocolo en vigor (`{ : >> "$1"; } || "$FAIL" "$5 lock could not be opened for writing"`); probada con un directorio de root con modo 0644 en la ruta del cerrojo, que pasa la comprobación de dueño y modo y no admite abrirse para escritura. Pruebas: cinco de punta a punta nuevas; la del digest predecesor exige la línea con el diario en `PRE_DDL` y en `DDL_STARTED` (ítem 11). (c) **C2, la foto donde no hay Oficina.** La prueba de la foto (nota 5) se salta con `not an Office host: there is no real Office to photograph` si la selección real no existe, antes de la primera foto: en un corredor de CI con `sudo` y sin Oficina moría por nombre; en un host de Oficina sigue igual de estricta. (e) **Ítem 13 (29-dic), los dos Important de la re-revisión acotada —los dos, texto del runbook que la oleada añadió; el activador no se toca—.** **I1, el digest anterior en una terminal nueva.** El paso 8 publica el destino en la selección y solo la vuelta atrás (`restore-previous`) la repone; con un diario de esta activación en su sitio, el bloque que mide los digests del punto 2 medía como «anterior» el digest del destino, y en una terminal nueva —el camino normal, porque un fallo cierra la shell— la reanudación (punto 5) y la vuelta atrás (punto 7) se negaban las dos por «another predecessor digest». Ahora elige solo: si existe `/opt/axioma-office-pair/activation-journal.json`, `PREVIOUS_MANIFEST_SHA256` sale del diario —`previous_selection_b64`, la selección anterior entera en base64, leída como la lee `journal_predecessor_is`; el diario no tiene una clave más directa para ese digest—; si no existe, de la selección viva como antes; y dice de dónde salió (`PREVIOUS_MANIFEST_SHA256 measured from the activation journal` / `… from the live selection`). **I2, Restaurar pegado solo.** Restaurar hacía `DROP DATABASE axioma_office` sin mirar la base temporal; pegado solo sin hashes guardados —antes de Guardar y Contar, o repegado tras una restauración completa, que ya la borró— se llevaba los hashes vivos y moría después en el `UPDATE … JOIN`. Ahora, antes de su primera escritura, cuenta lo mismo que Contar (filas guardadas mayor que 0 y 0 sin forma bcrypt) y, si no se cumple o la base temporal no responde (`ERROR 1146` o `1049`), se niega mandando a «Repetir una restauración cortada» sin tocar `axioma_office`: la promesa de la sección —cada bloque se puede volver a pegar solo— queda cierta y completa. Pruebas textuales: dos nuevas (el bloque del punto 2 nombra el diario, `previous_selection_b64` y las dos rutas, y la frase de la terminal nueva nombra ese bloque; en Restaurar el conteo precede al `DROP`, nada escribe antes y el mensaje nombra «Repetir una restauración cortada») y la del dobleo de la barra cuenta tres literales. De paso, en la misma sección: `DUMP` en otra terminal se consigue volviendo a pegar el bloque del respaldo, que es autónomo (y toma otro respaldo); con el diario en `PRE_DDL` un cerrojo que no se toma no imprime `RECOVERY_REQUIRED`, solo la causa y la de los servicios detenidos; y «Repetir una restauración cortada» ya no manda repetir Medir (Restaurar re-mide todo lo suyo) y distingue los dos casos de conteos que no pasan: con 0 cuentas el bloque vigilado sí borra la base temporal y se repite desde Guardar; con cuentas y algún hash sin forma bcrypt, parar y no borrarla a mano.

### Task 5: Ensayo ida y vuelta en clon y sección del runbook

**Files:**
- Create: `ops/virtualoffice/tests/office-upgrade-drill.sh` (lanzador de root: solo comprueba y delega)
- Create: `ops/virtualoffice/tests/office-upgrade-drill.py` (la lógica del ensayo; se prueba con dobles)
- Modify: `docs/runbooks/office-dedicated-stack.md` (nueva `## 5. Actualizar a otro release`, al final)
- Test: `backend/tests/test_office_pair_install.py` (dos pruebas nuevas), `backend/tests/test_office_upgrade_drill.py` (nuevo)

**Enmienda de la controladora (29-dic, antes de despachar la Tarea 5):** el ensayo es un guion de root que usa `docker` y `runuser`, y nadie puede ejecutarlo entero antes de la Tarea 6 (hace falta un release instalado). Para que no llegue roto a esa tarea, la lógica va en Python y se prueba con dobles de `docker` y `runuser` en el `PATH`; el `.sh` queda como lanzador para conservar la interfaz. La Tarea 1 levanta su desechable con `--network none` y le habla desde dentro (`docker exec`); el ensayo necesita además que el migrador —que corre en el anfitrión como `officemigrate`— alcance la base, así que publica un puerto solo en `127.0.0.1`. El tramo «levantar, importar, crear el principal, responder el puerto» sí se comprueba de verdad aquí, con un volcado sintético (paso 5).

**Interfaces:**
- Produce: `office-upgrade-drill.sh --previous-release DIR --target-release DIR --dump FILE [--migrate-env /etc/axioma-office/migrate.env]`.
  - **Lanzador** (`office-upgrade-drill.sh`): `#!/bin/bash -p`, `set -euo pipefail`; si el uid efectivo no es 0, una línea en stderr y salida 2; si no hay `docker` en el `PATH`, una línea en stderr y salida 77; si no, `exec /usr/bin/python3 -I <su propio directorio>/office-upgrade-drill.py "$@"`. No lleva más lógica.
  - **Módulo** (`office-upgrade-drill.py`): levanta un `mariadb:12.3.3` desechable con `--pull never`, nombre `axioma-office-drill-test-<pid>`, `MARIADB_DATABASE=axioma_office`, contraseña raíz desechable por un `--env-file` en modo `0600` dentro de su directorio temporal (nunca en argv), `--tmpfs /var/lib/mysql:rw,size=1g`, los mismos `--character-set-server` y `--collation-server` de la Tarea 1, `server_id` y `hostname` propios, y un puerto publicado SOLO en `127.0.0.1`. Importa el volcado, crea el principal de migración con una contraseña desechable y los privilegios exactos que otorga el aprovisionador (`ops/migration/provision-db-runtime.sh:372-384`: `GRANT USAGE ON *.*` y `SELECT, INSERT, UPDATE, DELETE, CREATE, DROP, ALTER, INDEX, TRIGGER, REFERENCES, CREATE VIEW` sobre la base, nada más; ni `ALL`, ni `SUPER`, ni `GRANT OPTION`), comprueba que el puerto responde desde el anfitrión y corre el migrador de cada release como `officemigrate`, con `runuser -u officemigrate -- <release>/jax-platform/backend/.venv/bin/python -I -B -c "<runpy de office_db_migrate>" <release>/jax-platform/backend` tal como lo lanza la unidad `axioma-office-migrate.service` que instala el instalador base (leer su `ExecStart` y reproducirlo), con un entorno construido desde cero a partir de `--migrate-env` donde solo cambian `JAX_DB_HOST`, `JAX_DB_PORT`, `JAX_DB_USER`, `JAX_DB_PASSWORD`, `OFFICE_DB_SERVER_ID` y `OFFICE_DB_HOSTNAME`, más `JAX_REPO_PATH=<release>/jax` y `PATH=/usr/bin:/bin`, y ninguna otra variable del anfitrión. Secuencia: migrador anterior → migrador destino → migrador anterior otra vez.
  - **Salida:** UNA línea JSON en stdout, `{"forward":"ok|failed","rollback":"ok|restore_required","previous":"<sha>","target":"<sha>","dump_sha256":"<hex>","steps":{"previous":"ok|failed","target":"ok|failed","rollback":"ok|failed"}}`, donde `previous` y `target` son la `jax_platform_revision` del `pair-manifest.json` de cada release y `dump_sha256` es el sha256 del archivo `--dump`; `forward` es `ok` solo si los dos primeros pasos salieron 0, y `rollback` es `restore_required` si el tercero no salió 0. Código 0 si `forward == "ok"`, 3 si no. Si el ensayo no llega a correr el primer migrador (volcado ausente o ilegible, imagen ausente, contenedor que no arranca, importación o principal que fallan, otro `axioma-office-drill-test-*` ya presente): stderr `drill refused: <causa>`, código 1, sin línea JSON. El contenedor y el directorio temporal se quitan en toda salida, señales incluidas (SIGTERM y SIGHUP como en la Tarea 1); la stderr de cada migrador pasa a la del ensayo con una etiqueta de paso. Nunca escribe nada fuera del contenedor desechable y de su directorio temporal, y nunca imprime un valor del entorno.

- [ ] **Step 1: Write the failing tests** en `backend/tests/test_office_pair_install.py` (dos; la segunda ata el runbook al guion para que no cite banderas ni mensajes que el activador no tiene):

```python
def test_upgrade_runbook_orders_backup_and_drill_before_activation_and_names_rollback():
    runbook = (SCRIPT.parents[2] / "docs/runbooks/office-dedicated-stack.md").read_text(encoding="utf-8")
    section = runbook[runbook.index("## 5. Actualizar a otro release"):]
    assert runbook.index("## 5. Actualizar a otro release") > runbook.index("## 4. Correo y publicación")
    assert section.index("axioma-office-db-backup --output-dir") < section.index("axioma-office-pair-activate --release")
    assert section.index("office-upgrade-drill.sh --previous-release") < section.index("axioma-office-pair-activate --release")
    assert "--rollback" in section and "RESTORE_REQUIRED" in section
    assert "/api/apariencia" in section and "/api/virtual-office/session" in section
    assert "activate-platform-pair-release.sh" not in runbook and "bootstrap-pair-predecessor.py" not in runbook


ACTIVATOR_FLAGS = {"--release", "--source", "--revision", "--expected-jax-sha", "--expected-manifest-sha256",
                   "--previous-manifest-sha256", "--measured-grantee-host", "--worker-wheelhouse", "--skip-workers", "--rollback"}


def test_upgrade_runbook_names_only_flags_the_activator_accepts_and_only_lines_it_prints():
    runbook = (SCRIPT.parents[2] / "docs/runbooks/office-dedicated-stack.md").read_text(encoding="utf-8")
    section = runbook[runbook.index("## 5. Actualizar a otro release"):]
    script = (SCRIPT.parents[2] / "ops/virtualoffice/activate-office-pair-release.sh").read_text(encoding="utf-8")
    installer = (SCRIPT.parents[2] / "ops/virtualoffice/install-office-base-runtime.sh").read_text(encoding="utf-8")
    joined = " ".join(line.rstrip("\\") for line in section.splitlines())
    commands = re.findall(r"axioma-office-pair-activate\s+([^`\n]*)", joined)
    assert commands, "the section does not activate the pair"
    for command in commands:
        for flag in re.findall(r"(?<![\w-])--?[a-z][a-z0-9-]*", command):
            assert flag in ACTIVATOR_FLAGS, flag
    assert "--kill-at" not in section and "--root" not in section
    for line in ("RECOVERY_REQUIRED", "RESTORE_REQUIRED", "Office pair activated", "Office pair rolled back to",
                 "a rollback was interrupted; rerun with --rollback", "the Office services are stopped",
                 "WARNING: delivery timer left disabled", "finish by hand from the runbook"):
        assert line in section, line
        assert line in script, line
    refused = "installed Office database files differ from the target release; the database phase is required first"
    assert refused in section and refused in installer
```

Esa prueba necesita `import re` en el archivo (hoy no lo importa). Si el formato del runbook parte un comando en varias líneas con acentos graves por medio, ajusta el parseo a ese formato; lo que no cambia es que tiene que revisar TODAS las invocaciones de `axioma-office-pair-activate` de la sección. `ACTIVATOR_FLAGS` es exactamente la línea de uso del guion (`activate-office-pair-release.sh:40`): si el guion cambia de banderas, la prueba debe fallar hasta que alguien la mire. El mensaje de «database phase is required first» lo imprime el instalador base (`install-office-base-runtime.sh:141`), no el activador: por eso se coteja contra ese archivo.

**Enmienda de la revisión final de rama (29-dic; N1 y N5 a):** una tercera prueba del runbook, `test_upgrade_runbook_rolls_back_with_the_same_command_as_the_activation`, exige que la invocación con `--rollback` sea literalmente la de la activación con `--rollback` al final, `--worker-wheelhouse "$WHEELHOUSE"` incluida; y en la Tarea 4 dos pruebas de punta a punto corren la vuelta atrás como la escribe el runbook (una con `--worker-wheelhouse` y sin `--skip-workers`; otra sin ninguna de las dos) y afirman que ningún instalador de trabajadores corrió. El arnés con `--skip-workers` por omisión y esta prueba mirando solo banderas citadas dejaban la vuelta atrás del runbook fuera de toda cobertura: el activador la rechazaba con salida 2, antes del cerrojo, por falta de wheelhouse.

- [ ] **Step 2: Run tests to verify they fail** — `cd backend && python -m pytest tests/test_office_pair_install.py -q` → FALLAN (no existe la sección).
- [ ] **Step 3: Write the failing tests** del ensayo en `backend/tests/test_office_upgrade_drill.py` (todas FALLAN porque el módulo no existe). El módulo se carga por ruta con `importlib.util.spec_from_file_location`, como hace `tests/test_office_db_backup.py:168`. Los dobles van en un directorio temporal puesto al frente del `PATH`: `docker` (apunta cada argv a un registro y hace lo mínimo que le pida un archivo de guion: `run` imprime un id, `exec` sale 0 o falla, `ps -a` imprime nada o un sobrante, `port` imprime `127.0.0.1:33060`, `rm -f` sale 0) y `runuser` (apunta argv y entorno a un archivo y sale con el código que diga el guion). Pruebas:
  1. Lanzador: `#!/bin/bash -p`; sale 2 sin root y 77 sin `docker` (ejecutándolo cuando la corrida no es root; si pytest corre como root, la de root se comprueba por texto); `exec /usr/bin/python3 -I …/office-upgrade-drill.py "$@"`; ninguna otra orden que no sea una comprobación.
  2. Camino feliz: UNA línea en stdout, igual al contrato, `forward` y `rollback` en `ok` y los tres pasos en `ok`; código 0.
  3. El `docker run`: `--pull never`, imagen `mariadb:12.3.3`, nombre con el prefijo `axioma-office-drill-test-`, publicación solo en `127.0.0.1` (nunca `0.0.0.0` ni `::`), `--env-file` a un archivo `0600` del directorio temporal, tmpfs; ninguna contraseña en argv.
  4. Tres llamadas a `runuser`, en orden anterior → destino → anterior, cada una con `-u officemigrate` y el `ExecStart` del migrador del release que le toca.
  5. El entorno de cada migrador: las claves de `--migrate-env` que no cambian, con su valor intacto; las seis cambiadas; `JAX_REPO_PATH=<release>/jax`; `PATH=/usr/bin:/bin`; una variable centinela del anfitrión no llega.
  6. Los privilegios del principal de migración: exactamente la lista; sin `ALL`, `SUPER` ni `GRANT OPTION`.
  7. El migrador destino falla: `forward` en `failed`, código 3, el tercer paso corre igual y `steps` lo dice.
  8. El tercer paso falla: `forward` en `ok`, `rollback` en `restore_required`, código 0.
  9. El primer paso falla: `forward` en `failed`, código 3.
  10. Rechazos antes del primer migrador (volcado ausente; `docker run` falla; la importación falla; ya hay un `axioma-office-drill-test-*`): `drill refused: …`, código 1, sin JSON, y `rm -f` del contenedor cuando llegó a crearse.
  11. SIGTERM con un migrador bloqueado: el contenedor se quita y la salida no es 0.
  12. Ningún valor del entorno (un centinela en `--migrate-env`) aparece en stdout ni stderr; `dump_sha256` es el sha256 del archivo; el directorio temporal no queda.
  13. **(Enmienda de la revisión final de rama, 29-dic, m2; caso exigido, aún sin implementar)** Repetir el bloque de restauración del runbook tras un corte: con el desechable del ensayo, correr ese bloque dos veces simulando el corte en cada uno de sus estados —antes del `DROP`, con la importación completa, con la importación a medias y entre el `DROP`/`CREATE` y la importación— y afirmar en cada uno lo que el runbook dice: con la tabla de hashes guardados en la base temporal, esa base no se borra y el segundo intento sigue solo desde el conteo; sin ella, se borra con el bloque vigilado y se repite desde el principio; y al final ninguna cuenta queda sin hash bcrypt. Hasta que exista, lo mide a mano el paso 1b de la Tarea 6 sobre el bloque corregido.
- [ ] **Step 4: Implement the drill** (`office-upgrade-drill.sh` y `office-upgrade-drill.py`) como fija la interfaz → las 12 PASAN y `bash -n` del lanzador sale 0.
- [ ] **Step 5: Comprobar de verdad el tramo que no necesita un release instalado** (excepción acotada de la controladora a las reglas «sin `sudo`» y «sin `docker`», solo para este paso): un arnés propio bajo `/tmp` carga el módulo por ruta y corre únicamente levantar el desechable → esperar a que responda → importar el volcado sintético `.superpowers/sdd/2026-12-28-fase0-actualizar-par-oficina/planb/eventos.dump` → crear el principal → comprobar que el puerto publicado responde desde el anfitrión → quitar el contenedor. Todo con `sudo -n docker` o `sudo -n python3`; `--pull never`; solo contenedores con el prefijo `axioma-office-drill-test-`. Antes y después: `sudo -n docker ps -a --filter name=axioma-office-drill-test- --format '{{.Names}}'` vacío, y el contenedor de la Oficina (`axioma-office-mariadb`) con el mismo id, estado y hora de arranque. Anotar en el informe lo medido (si la imagen `mariadb:12.3.3` no está en la caché, es un rechazo esperado: reportarlo, no descargar nada).
- [ ] **Step 6: Escribir la sección 5 del runbook**, en este orden: (1) requisitos — SHA con CI verde y veredicto, `SOURCE` como en la §1, `MEASURED_HOST`; (2) construir el par con `platform_predecessor` y `jax_predecessor` iguales al par instalado y adoptarlo (remite a `despliegue.md` §1 y a la §3 de este runbook); (3) instalar desde `SOURCE` las cuatro herramientas nuevas (`axioma-office-base-install`, `axioma-office-pair-install` —el activador lo llama con `--stage-only`—, `axioma-office-pair-activate`, `axioma-office-db-backup`) con los comandos `install` exactos, dueño, grupo y modo como los de la §1; (4) respaldo y ensayo con los dos comandos que fija la prueba, registrar el veredicto, y la regla de decisión: si `forward` no sale `ok`, o sale `ok` con `rollback` en `restore_required`, NO se activa — en el primer caso el volcado o el release no sirven de punto de partida; en el segundo la vuelta atrás exigiría restaurar el volcado (parada y pérdida de lo escrito desde el respaldo), y eso lo decide Fernando en ese momento, con su GO; (5) activar con todas las banderas obligatorias del uso (`--release --source --revision --expected-jax-sha --expected-manifest-sha256 --previous-manifest-sha256 --measured-grantee-host`) y `--worker-wheelhouse /opt/axioma-office-dedicated-wheelhouse`, cada valor tomado de donde el runbook dice medirlo, nunca de memoria; (6) verificar por conducta: las dos rutas, `is-active` de las tres unidades, `readlink current`, y registrar en OP 531 y `TRASPASO.md`; (7) volver atrás: **el mismo comando del punto (5) con `--rollback` al final, banderas y valores idénticos, `--worker-wheelhouse` incluida** (enmienda de la revisión final de rama, 29-dic: aquí decía solo «`--rollback`» y el runbook omitía el wheelhouse, que el activador exigía también para la vuelta atrás, así que el comando escrito salía con 2 antes del cerrojo; ahora el activador acepta la vuelta atrás con o sin `--worker-wheelhouse` y con `--skip-workers`, porque no la usa en ningún paso); qué significa `RESTORE_REQUIRED` y el procedimiento de restauración (el diario sigue en su sitio y nada arranca; con el transporte admin `DROP DATABASE axioma_office; CREATE DATABASE axioma_office`, importar el volcado del recibo previo más reciente de esa revisión (**enmienda del 29-dic, ítem 14:** aquí decía «más antiguo»; ver la decisión 8 de la Tarea 4, revertida) y repetir el mismo comando con `--rollback`; **enmienda del 29-dic:** el volcado redacta los hashes bcrypt, así que antes del `DROP` los hashes vivos de `jax_users` se guardan dentro del servidor en una base temporal `axioma_restore_hashes` —nunca en un archivo ni en el terminal—, tras importar y antes de repetir `--rollback` se reaplican con un `UPDATE … JOIN` solo donde está el marcador, se afirma que ninguna fila queda sin forma bcrypt y se borra la base temporal — **enmienda de la revisión final de rama (m2): el bloque de restauración es re-entrante.** Si se corta y se repite, `CREATE DATABASE axioma_restore_hashes` falla con ERROR 1007 y la base temporal puede ser la ÚNICA copia de los hashes vivos: el discriminador del segundo intento es la tabla `axioma_restore_hashes.jax_users_password_hash` —si responde, la base temporal no se borra y se repite SOLO desde el conteo de hashes; si da ERROR 1146, se borra con el bloque vigilado y se repite desde el principio—, nunca el conteo de tablas de `axioma_office`, que no distingue una importación completa de una cortada—), marcado como «solo con el GO de Fernando en ese momento»; una vuelta atrás interrumpida (`a rollback was interrupted; rerun with --rollback`) se repite con el mismo comando; `RECOVERY_REQUIRED` (la migración nueva pudo confirmarse) se reanuda con el mismo comando o se rueda atrás; y los callejones que deja el guion (`services_down_fail` con diario en su sitio, del que se sale repitiendo el comando o con `--rollback`, y `after_recover_fail`, el único que imprime `finish by hand from the runbook`; enmienda del 29-dic: `rollback_failed` no existe en el guion): leer en el guion el estado exacto que deja cada uno —selección, diario, unidades— y escribir los comandos exactos para salir de cada uno; en ninguno se toca el diario a mano; (8) el frontend después (`activate-public-release.sh`); (9) nota: `axioma-office-invitation-worker.timer` apunta a `jax_memory`, no forma parte de este procedimiento y su retiro es decisión pendiente; (10) un release que cambie los archivos de la base (`mariadb/docker-compose.yml` o la unidad `axioma-office-database.service`): el instalador base se niega en el paso 9 de la activación, con los servicios ya detenidos y el diario en `DDL_STARTED`, con `installed Office database files differ from the target release; the database phase is required first`, y se sale con `--rollback` (enmienda del 29-dic: «antes de tocar nada» era falso; por eso dos `cmp` van antes del punto 4); el camino es repetir primero la fase `database` del instalador base con el mismo `--server-id` (leer esa rama del instalador y escribir los pasos exactos; comprobar en su texto que repetirla no cambia datos ni secretos), marcado «solo con el GO de Fernando en ese momento»; (11) un respaldo interrumpido con `kill -9` puede dejar un contenedor `axioma-office-restore-test-*` con hasta 1 GiB de `tmpfs`: el siguiente respaldo se niega y lo nombra; se quita con `docker rm -f <nombre>`, nunca uno que no empiece por ese prefijo; (12) `--skip-workers` es solo para el ensayo: no instala el runtime de entrega, así que entre dos revisiones que lo cambien el paso del temporizador deja el correo apagado con `WARNING: delivery timer left disabled; rerun enable-office-delivery-timer.sh after fixing its preflight`; en producción siempre con `--worker-wheelhouse`; (13) archivos que el activador deja en la raíz del par y que no se borran a mano: `.activation.lock` y `.runtime.lock` (cerrojos), `activation-timer.was-active` (si una corrida interrumpida dejó el temporizador de correo apagado, la siguiente lo repone a partir de él), `helper-snapshots/` (las instantáneas de auxiliares de cada activación) y `activation-journal.rolled-back-<UTC>.json` (los diarios de las vueltas atrás terminadas); (14) el ensayo deja también `axioma-office-drill-test-*` si lo matan a mitad: se quita igual que en (11), y el siguiente ensayo se niega mientras exista; (15) **enmienda de la revisión final de rama (N2 y o1):** cada bloque de `bash` de la sección empieza por `set -euo pipefail`, nombra su causa después de cada `test` o `cmp -s` mudo, y un bloque que se pegue en una terminal nueva re-mide lo que le falta (`SHA` desde el diario de la activación; los dos digests del punto 2 derivados del par adoptado en disco) o dice con todas las letras qué fijar antes: la ventana de mantenimiento dura horas y abrir otra terminal es lo normal.
- [ ] **Step 7: Run all tests to verify they pass** → las tres del runbook (la tercera, añadida en la ronda de corrección, ata el bloque de restauración a `REDACTED` y `HASH` de `office-db-backup.py`) y las 12 del ensayo PASAN (`cd backend && python -m pytest tests/test_office_pair_install.py tests/test_office_upgrade_drill.py -q`).
- [ ] **Step 8: Commit** — `git add ops/virtualoffice/tests/office-upgrade-drill.sh ops/virtualoffice/tests/office-upgrade-drill.py docs/runbooks/office-dedicated-stack.md backend/tests/test_office_pair_install.py backend/tests/test_office_upgrade_drill.py && git commit -m "docs(office): procedimiento de actualización del par y ensayo en clon (OP 531)"``

### Task 6: Ensayo real, pisos de CI y cierre

**Files:**
- Modify: `.github/workflows/policy.yml:3876` (`PISO_PASSED`), `:5014` (`JAX_CI_MIN_PASSED`)
- Modify: `TRASPASO.md`

- [ ] **Step 1: Ensayo real en hall9000** con la ventana de Fernando abierta (`~/claude-skills/bin/ventana estado` → abierta), sin tocar producción. Solo lee la base de la Oficina y levanta contenedores desechables:
  ```bash
  OUT=/srv/jax-data/respaldo-oficina/manual-$(date -u +%Y%m%dT%H%M%SZ)
  sudo install -d -o root -g root -m 0700 "$OUT"
  sudo python3 -I ops/virtualoffice/office-db-backup.py --output-dir "$OUT"
  sudo ops/virtualoffice/tests/office-db-backup-disposable.sh
  sudo ops/virtualoffice/tests/office-upgrade-drill.sh --previous-release /opt/axioma-office-pair/current --target-release /opt/axioma-office-pair/current --dump "$OUT"/axioma_office-*.sql
  ```
  Con el mismo release como anterior y destino, `forward` y `rollback` deben salir `ok`; anotar el volcado, su `sha256` y el veredicto. Al terminar: ningún contenedor `axioma-office-restore-test-*` ni `axioma-office-drill-test-*` (`docker ps -a --filter name=axioma-office-`), y el contenedor `axioma-office-mariadb` con el mismo id, estado y hora de arranque que antes.
- [ ] **Step 1b (enmienda del 29-dic): ensayar el bloque de restauración del runbook (punto 7)** en un desechable `mariadb:12.3.3`, con el mismo arnés acotado: el literal del regex bcrypt leído por un servidor real (`SELECT @@sql_mode` sin `NO_BACKSLASH_ESCAPES`; el conteo con el literal doblado sobre filas `$2a$`, `$2b$`, `$2y$`, el marcador y un valor que no es bcrypt; y el literal con una barra sola, para probar cuál lee el servidor); la forma de la salida `N<TAB>M` por el transporte real; los heredocs de varias sentencias por `docker exec -i`; el `UPDATE … JOIN … WHERE marcador` sobre una importación real del volcado, con hashes sintéticos en lugar de los vivos; los conteos de objetos contra el recibo; el segundo intento cuando ya existe la base temporal. También, solo lectura, el `sql_mode` y el conteo de hashes sin forma bcrypt en el contenedor de producción, para saber antes de un incidente si el bloque se negaría. Evidencia antes y después como en el paso 1. **Enmienda de la revisión final de rama (29-dic):** repetirlo sobre el bloque corregido —solo los resúmenes del volcado y de su recibo (F1), el dobleo exacto de la barra (m1) y la re-entrancia con el discriminador de la tabla de la base temporal (m2)—, incluido el segundo intento en cada estado del corte.
- [ ] **Step 2: Subir los pisos de CI.** Abrir el PR de la rama; la corrida sin base y la de con base imprimen el `passed` medido (y `PISO ROTO` mientras el piso no se suba). Fijar `JAX_CI_MIN_PASSED` y `PISO_PASSED` a las cifras medidas sobre ese mismo SHA; `MAX_SKIPS` se queda en 1. Archivo reservado: lo integra Fernando o una sesión con su ventana.
- [ ] **Step 3: Ejecutar el recorrido completo** `cd backend && python -m pytest -q tests/test_office_db_backup.py tests/test_office_pair_install.py tests/test_office_base_runtime_upgrade.py tests/test_office_pair_activation_e2e.py tests/test_office_upgrade_drill.py tests/test_platform_pair_activation_contract.py` → todo PASA; `bash -n` de los cinco guiones nuevos o modificados.
- [ ] **Step 4: Cerrar el traspaso** — entrada nueva al inicio de `# Traspaso · Virtual Office` con qué quedó hecho, el veredicto del ensayo y qué falta (producción no se tocó).
- [ ] **Step 5: Commit** — `git add .github/workflows/policy.yml TRASPASO.md && git commit -m "ci(office): subir los pisos por las pruebas de actualización del par (OP 531)"` (archivo reservado: lo integra Fernando o una sesión con su ventana)
