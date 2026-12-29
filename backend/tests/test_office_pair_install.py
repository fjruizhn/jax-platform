"""The first Office release owns a selector that JAX cannot advance."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "ops/virtualoffice/install-office-pair-release.py"


def test_office_units_and_launcher_do_not_follow_the_global_jax_selector():
    base = SCRIPT.parent
    launcher = (base / "office-pair-exec.py").read_text(encoding="utf-8")
    assert "/opt/axioma-office-pair" in launcher
    assert "/etc/axioma-office/platform-pair-selection.json" in launcher
    assert "/opt/jax-platform-pair" not in launcher
    assert "/etc/jax/platform-pair-selection.json" not in launcher
    for name in ("axioma-office-backend.service", "axioma-office-migrate.service"):
        unit = (base / "systemd" / name).read_text(encoding="utf-8")
        assert "/usr/local/libexec/axioma-office-pair-exec.py" in unit
        assert "/usr/local/libexec/jax-platform-pair-exec.py" not in unit


def test_first_install_keeps_selector_traversable_without_exposing_credentials(tmp_path):
    base = SCRIPT.parent
    installer = (base / "install-office-base-runtime.sh").read_text(encoding="utf-8")
    readiness = (base / "office-base-artifact-readiness.sh").read_text(encoding="utf-8")
    assert "install -d -o root -g root -m 0711 /etc/axioma-office\n" in installer
    assert "install -d -o root -g root -m 0700 /etc/axioma-office/mariadb" in installer
    assert "$(stat -c '%a' /etc/axioma-office) == 711" in readiness
    assert "$(stat -c '%a' \"$path\") == 700" in readiness
    assert "stat -c '%U:%G:%a' /etc/axioma-office/deployment.env" in readiness
    assert readiness.index("if [[ $phase == migration || $phase == services || $phase == upgrade ]]; then") < readiness.index(
        "stat -c '%U:%G:%a' /etc/axioma-office/deployment.env")

    # Execute the real pre-read guard against a disposable stand-in for the
    # production path. A world-readable secret must fail before parsing it.
    provision = (SCRIPT.parents[2] / "ops/migration/provision-db-runtime.sh").read_text(encoding="utf-8")
    env_file = tmp_path / "deployment.env"
    env_file.write_text("OFFICE_DEDICATED_DB=1\n", encoding="utf-8")
    env_file.chmod(0o644)
    script = tmp_path / "provision-db-runtime.sh"
    script.write_text(provision.replace("/etc/axioma-office/", str(tmp_path) + "/"), encoding="utf-8")
    failed = subprocess.run(["bash", str(script), "--plan", "--env", str(env_file)],
                            capture_output=True, text=True, check=False)
    assert failed.returncode != 0
    assert "Office deployment environment is absent or unsafe" in failed.stderr


def test_first_install_runbook_adopts_without_jax_activation_and_imports_owner_before_start():
    runbook = (SCRIPT.parents[2] / "docs/runbooks/office-dedicated-stack.md").read_text(encoding="utf-8")
    assert "sudo /usr/local/libexec/adopt-pair-root.py" in runbook
    assert "sudo /usr/local/libexec/bootstrap-pair-predecessor.py" not in runbook
    assert "sudo /usr/local/libexec/activate-platform-pair-release.sh" not in runbook
    assert runbook.index('"$PAIR/ops/virtualoffice/import-owner.py"') < runbook.index(
        'sudo systemctl enable --now axioma-office-backend.service')
    assert "sudo systemctl is-enabled --quiet axioma-office-backend.service" in runbook


def test_first_install_runbook_supplies_invitation_configuration_before_runtime_provisioning():
    runbook = (SCRIPT.parents[2] / "docs/runbooks/office-dedicated-stack.md").read_text(encoding="utf-8")
    first_runtime_plan = runbook.index('sudo "$PROVISION" --plan --skip-os-identities')
    for key in (
        "JAX_DB_HOST", "JAX_DB_PORT", "JAX_DB_NAME", "JAX_DB_GRANTEE_HOST",
        "JAX_RUNTIME_DB_USER", "JAX_MIGRATE_DB_USER", "OFFICE_DEDICATED_DB",
        "OFFICE_DB_SERVER_ID", "OFFICE_DB_HOSTNAME", "OFFICE_MFA_POLICY",
        "OFFICE_MFA_CHALLENGE_LIFETIME_SECONDS", "OFFICE_MFA_CHALLENGE_MAX_ATTEMPTS",
        "OFFICE_MFA_ENROLLMENT_LIFETIME_SECONDS", "OFFICE_MFA_RECENCY_SECONDS",
        "OFFICE_MFA_RECOVERY_CODE_COUNT",
        "OFFICE_BACKEND_BIND", "OFFICE_BACKEND_PORT", "OFFICE_BROKER_ALLOWED_BASE_URLS",
        "JAX_ENVIRONMENT", "JAX_PUBLIC_HOST_ORIGIN_BINDINGS",
        "JAX_OPERATIONAL_TRUSTED_HOSTS", "JAX_TRUSTED_PROXIES",
        "JAX_REFRESH_COOKIE_SECURE", "JAX_JWT_SECRET", "FERNET_KEY",
        "OFFICE_INVITATION_LIFETIME_SECONDS", "OFFICE_INVITATION_CLAIM_TIMEOUT_SECONDS",
        "OFFICE_INVITATION_STALE_CLAIM_BATCH_LIMIT", "OFFICE_INVITATION_EXPIRY_SWEEP_BATCH_LIMIT",
        "OFFICE_INVITATION_DELIVERY_BATCH_LIMIT", "OFFICE_INVITATION_PUBLIC_BASE_URL",
        "OFFICE_PUBLIC_ORIGIN",
    ):
        assert f"{key}=" in runbook[:first_runtime_plan]
    assert "FRONTEND_ORIGIN=https://virtualoffice.axioma-ia.io" in runbook[:first_runtime_plan]


def test_upgrade_runbook_orders_backup_and_drill_before_activation_and_names_rollback():
    runbook = (SCRIPT.parents[2] / "docs/runbooks/office-dedicated-stack.md").read_text(encoding="utf-8")
    section = runbook[runbook.index("## 5. Actualizar a otro release"):]
    assert runbook.index("## 5. Actualizar a otro release") > runbook.index("## 4. Correo y publicación")
    assert section.index("axioma-office-db-backup --output-dir") < section.index("axioma-office-pair-activate --release")
    assert section.index("office-upgrade-drill.sh --previous-release") < section.index("axioma-office-pair-activate --release")
    assert "--rollback" in section and "RESTORE_REQUIRED" in section
    assert "/api/apariencia" in section and "/api/virtual-office/session" in section
    # Section 3 names both tools to forbid them for the first install, so only
    # the upgrade procedure is held to this: it must not name them at all.
    assert "activate-platform-pair-release.sh" not in section and "bootstrap-pair-predecessor.py" not in section


# Exactly the usage line of the activator: if the script changes its flags,
# this fails until someone looks.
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
                 "WARNING: delivery timer left disabled", "finish by hand from the runbook",
                 # Final review wave: the one line of every refused resume, with or without a rollback before it.
                 "the Office services were stopped by the activation that was interrupted and its journal remains; "
                 "this command refuses again the same way, so the way back is the same command with --rollback",
                 "nothing was stopped by this run",
                 # Item 14: the rollback whose previous API does not answer, and a journal the script cannot read.
                 "the previous release could not be started", "the activation journal cannot be read"):
        assert line in section, line
        assert line in script, line
    refused = "installed Office database files differ from the target release; the database phase is required first"
    assert refused in section and refused in installer


def test_upgrade_runbook_rolls_back_with_the_same_command_as_the_activation():
    runbook = (SCRIPT.parents[2] / "docs/runbooks/office-dedicated-stack.md").read_text(encoding="utf-8")
    section = runbook[runbook.index("## 5. Actualizar a otro release"):]
    joined = " ".join(line.rstrip("\\") for line in section.splitlines())
    # An invocation of the tool always starts with --release: the install line of point 3
    # ends in the tool's name and captures only what follows it up to the closing fence.
    activations = [command.split() for command in re.findall(r"axioma-office-pair-activate\s+([^`\n]*)", joined)
                   if command.strip().startswith("--release")]
    rollbacks = [command for command in activations if "--rollback" in command]
    forwards = [command for command in activations if "--rollback" not in command]
    assert len(rollbacks) == 1 and len(forwards) == 1
    wheelhouse = forwards[0].index("--worker-wheelhouse")
    assert forwards[0][wheelhouse + 1] == '"$WHEELHOUSE"'
    # The way back is literally the way forward with --rollback: the wheelhouse included.
    assert rollbacks[0][:-1] == forwards[0] and rollbacks[0][-1] == "--rollback"


def _restore_section() -> str:
    runbook = (SCRIPT.parents[2] / "docs/runbooks/office-dedicated-stack.md").read_text(encoding="utf-8")
    return runbook[runbook.index("**`RESTORE_REQUIRED`"):]


def _upgrade_section() -> str:
    runbook = (SCRIPT.parents[2] / "docs/runbooks/office-dedicated-stack.md").read_text(encoding="utf-8")
    return runbook[runbook.index("## 5. Actualizar a otro release"):]


def _blocks(section: str) -> list[str]:
    return re.findall(r"```bash\n(.*?)```", section, re.S)


def _logical_lines(block: str) -> list[str]:
    """The block without its line continuations: one entry per command line."""
    lines = []
    for line in block.splitlines():
        if lines and lines[-1].endswith("\\"):
            lines[-1] = lines[-1][:-1] + line
        else:
            lines.append(line)
    return lines


def test_every_bash_block_of_the_upgrade_runbook_starts_with_the_shell_options():
    # Each block is pasted on its own, maybe in a new terminal hours later: the options of the
    # first block reach no other, and without them a failing test or cmp was mute and a failed
    # pipe installed what it had read, which was nothing.
    blocks = _blocks(_upgrade_section())
    assert len(blocks) >= 20
    assert [block.splitlines()[0] for block in blocks] == ["set -euo pipefail"] * len(blocks)


def test_upgrade_runbook_blocks_name_their_causes_and_remeasure_what_a_new_terminal_lacks():
    section = _upgrade_section()
    blocks = _blocks(section)
    # Every test and every cmp says what failed before it cuts the block.
    for number, block in enumerate(blocks, 1):
        for line in _logical_lines(block):
            if re.match(r"(sudo\s+)?test\s", line) or "sudo cmp -s" in line:
                assert "echo " in line and line.endswith("exit 1; }"), (number, line)
    # The digests of the adopted pair are measured on disk, never typed in again over the measured ones.
    assert "JAX_SHA='" not in section and "PAIR_MANIFEST_SHA256='" not in section
    assert "JAX_SHA=${BASH_REMATCH[1]}" in section
    # The blocks that come after a stopped Office, maybe hours later, read the revision from the journal.
    journal = '["target_release"].rsplit("/", 1)[-1][:40]'
    measuring = [block for block in blocks if "PRE_RECEIPT=" in block]
    assert len(measuring) == 2 and all("SHA=$(sudo python3 -I -c" in block and journal in block for block in measuring)
    # The one read of a directory only root crosses is made as root.
    assert [line for line in section.splitlines() if "compose.yml" in line and "grep" in line] == [
        'sudo env GIT_NO_REPLACE_OBJECTS=1 git -C "$SOURCE" show "$SHA:ops/virtualoffice/mariadb/docker-compose.yml" | grep -F \'image:\'',
        "sudo grep -F 'image:' /etc/axioma-office/mariadb/compose.yml"]


def test_upgrade_runbook_restore_keeps_the_live_password_hashes_inside_the_server():
    section = _restore_section()
    backup = (SCRIPT.parents[2] / "ops/virtualoffice/office-db-backup.py").read_text(encoding="utf-8")
    redacted = re.search(r"^REDACTED = b'([^']+)'$", backup, re.M)[1]
    hashed = re.search(r'^HASH = re\.compile\(rb"([^"]+)"\)', backup, re.M)[1]
    # The dump carries the redaction marker where the live hashes were: the live
    # ones are copied aside before the DROP and given back after the import,
    # before the scratch copy is dropped and the rollback repeated.
    kept = "CREATE TABLE axioma_restore_hashes.jax_users_password_hash AS SELECT user_id, password_hash FROM axioma_office.jax_users;"
    order = [section.index("CREATE DATABASE axioma_restore_hashes;")]
    for step in (kept, "DROP DATABASE axioma_office;", f"WHERE u.password_hash='{redacted}'",
                 "DROP DATABASE axioma_restore_hashes;", "Repetir el mismo comando con `--rollback`"):
        order.append(section.index(step, order[-1] + 1))
    assert len(re.findall(r"DROP DATABASE axioma_restore_hashes;", section)) == 1
    # Every count demands the backup's own HASH shape: Contar, the gate of Restaurar before its
    # DROP and the count of Restaurar after giving the hashes back.  The SQL literal is that regex
    # with every backslash doubled: the server reads one of each pair.  A literal with single
    # backslashes matches nothing on a real server (measured), so the doubling is exact here.
    shapes = re.findall(r"NOT REGEXP '([^']+)'", section)
    doubled = hashed.replace("\\d", "[0-9]").replace("\\", "\\\\")
    assert shapes == ["^" + doubled + "$"] * 3


def test_upgrade_runbook_restore_compares_only_the_digests_of_the_dump_and_its_receipt():
    # The receipt carries the full path of the dump; sha256sum printed it next to its digest,
    # so comparing whole lines never matched and stopped every restoration at this check.
    checks = [line for line in _restore_section().splitlines() if "sha256sum" in line and "$PRE_DUMP" in line]
    assert checks, "the restoration does not check the dump against its receipt"
    for line in checks:
        assert """sha256sum "$PRE_DUMP" | cut -d' ' -f1""" in line, line
        assert '["sha256"]' in line and "basename" not in line, line


def test_upgrade_runbook_second_attempt_of_the_restore_keeps_the_scratch_copy_of_the_hashes():
    section = _restore_section()
    blocks = _blocks(section)
    # Creating the scratch copy and counting it are separate blocks: a second attempt repeats
    # the count without the creation, whose CREATE DATABASE fails with ERROR 1007.
    assert "ERROR 1007" in section
    creating = [block for block in blocks if "CREATE DATABASE axioma_restore_hashes;" in block]
    counting = [block for block in blocks if "HASH_COUNTS=" in block]
    assert len(creating) == 1 and len(counting) == 1
    assert "CREATE TABLE axioma_restore_hashes." in creating[0] and "HASH_COUNTS" not in creating[0]
    assert "CREATE DATABASE" not in counting[0]
    # The scratch copy is dropped by the restore block alone, after its zero count, never before.
    assert "se borra antes de seguir" not in section
    assert section.index("DROP DATABASE axioma_restore_hashes;") > section.index("""test "$ODD" = 0""")
    # How a cut restoration is repeated is decided by the table of the scratch copy.  The
    # tables of axioma_office say nothing: more than zero both before the DROP and after an
    # import that was cut or completed, and only after the DROP is the scratch copy unique.
    retry_at = section.index("**Repetir una restauración cortada.**")
    assert retry_at > section.index("Repetir el mismo comando con `--rollback`")
    retry = section[retry_at:]
    assert 'SELECT COUNT(*) FROM axioma_restore_hashes.jax_users_password_hash;' in retry
    assert 'table_schema = "axioma_office"' not in retry
    # The one block that drops the scratch copy refuses while the table holds a row.
    dropping = [block for block in _blocks(retry) if "DROP DATABASE IF EXISTS axioma_restore_hashes;" in block]
    assert len(dropping) == 1
    assert dropping[0].index("it is not dropped") < dropping[0].index("DROP DATABASE IF EXISTS axioma_restore_hashes;")


def test_upgrade_runbook_measures_the_previous_digest_from_the_journal_while_one_remains():
    section = _upgrade_section()
    # Step 8 of an activation publishes the destination in the live selection, and only the
    # rollback sets it back.  With a journal of that activation remaining, the block of the digests
    # of point 2 must not take the previous digest from the live selection: it names the
    # destination, and the resume and the rollback are both refused for that digest.
    measuring = [block for block in _blocks(section) if "ADOPTED=" in block]
    assert len(measuring) == 1
    lines = measuring[0].splitlines()
    assignments = [n for n, line in enumerate(lines) if line.lstrip().startswith("PREVIOUS_MANIFEST_SHA256=$(")]
    assert len(assignments) == 2
    from_journal, from_selection = (lines[n] for n in assignments)
    assert "previous_selection_b64" in from_journal and "/opt/axioma-office-pair/activation-journal.json" in from_journal
    assert "/etc/axioma-office/platform-pair-selection.json" in from_selection and "previous_selection_b64" not in from_selection
    gate = [n for n, line in enumerate(lines) if line.strip().startswith("if sudo test -e /opt/axioma-office-pair/activation-journal.json; then")]
    otherwise = [n for n, line in enumerate(lines) if line.strip() == "else"]
    end = [n for n, line in enumerate(lines) if line.strip() == "fi"]
    assert len(gate) == 1 and len(otherwise) == 1 and len(end) == 1
    assert gate[0] < assignments[0] < otherwise[0] < assignments[1] < end[0]
    # The manifest of current is compared only in the branch without a journal: with one, current
    # already points at the destination.
    current = [n for n, line in enumerate(lines) if "/opt/axioma-office-pair/current/pair-manifest.json" in line]
    assert len(current) == 1 and otherwise[0] < current[0] < end[0]
    # Each way says on screen where the digest came from, inside its own branch.
    for said, between in (("PREVIOUS_MANIFEST_SHA256 measured from the activation journal", (gate[0], otherwise[0])),
                          ("PREVIOUS_MANIFEST_SHA256 measured from the live selection", (otherwise[0], end[0]))):
        said_at = [n for n, line in enumerate(lines) if line.strip().startswith("echo ") and said in line]
        assert len(said_at) == 1 and between[0] < said_at[0] < between[1], said
    # In a new terminal the recipe pastes that block again, and it says where the digest comes
    # from.  The prose wraps, so it is read with its line breaks folded.
    recipe = " ".join(section[:section.index("```bash")].split())
    assert "volver a pegar el bloque que mide los digests del punto 2" in recipe
    assert "activation-journal.json" in recipe


def test_upgrade_runbook_restore_counts_the_kept_hashes_before_its_first_write():
    section = _restore_section()
    restoring = [block for block in _blocks(section) if "DROP DATABASE axioma_office;" in block]
    assert len(restoring) == 1
    lines = _logical_lines(restoring[0])
    drop = [n for n, line in enumerate(lines) if line.startswith("DROP DATABASE axioma_office;")]
    assert len(drop) == 1
    head = lines[:drop[0]]
    # Pasted alone without kept hashes (before Guardar and Contar, or pasted again once a complete
    # restoration dropped the scratch copy) the block used to DROP axioma_office first and die
    # later in the UPDATE against a scratch copy that was not there.  The count of Contar comes
    # first now, with the way back it names, and nothing before the DROP writes.
    counting = [n for n, line in enumerate(head) if "SELECT COUNT(*), COALESCE(SUM(password_hash NOT REGEXP" in line]
    assert len(counting) == 1
    assert "axioma_restore_hashes.jax_users_password_hash" in head[counting[0]]
    assert any("Repetir una restauración cortada" in line for line in head[counting[0]:])
    assert not any(re.search(r"\b(INSERT|UPDATE|DELETE|ALTER|TRUNCATE|CREATE|DROP|REPLACE|GRANT)\b", line) for line in head), head
    # The promise of the section, at its head, is true and complete.
    assert "se niega antes de tocar nada" in _upgrade_section()


def test_upgrade_runbook_restore_chooses_the_newest_receipt_of_the_revision():
    # M1 of the tier-3 audit of 29-dic: with two receipts of the same revision (a first attempt
    # rolled back and a new one) Medir and Restaurar took the oldest, the dump that lacks
    # everything written while the previous release served again.  Each fresh activation takes
    # its own dump before touching the database and a resume never repeats it, so the last of
    # the list is the one of the activation being undone; the glob stays per revision.
    section = _restore_section()
    measuring = [block for block in _blocks(section) if "PRE_RECEIPT=" in block]
    assert len(measuring) == 2
    for block in measuring:
        assert "glob.glob(f'/srv/jax-data/respaldo-oficina/pre-upgrade/*-{sys.argv[1]}/receipt.json')" in block
        assert "print(found[-1])" in block and "found[0]" not in block
    # The prose says which receipt and why; the oldest one is no longer named in the section.
    prose = " ".join(section[:section.index("```bash")].split())
    assert "Se importa el recibo **más reciente** de esa revisión" in prose
    assert "el volcado que tomó esa activación justo antes de tocar la base" in prose
    assert "más antiguo" not in _upgrade_section() and "oldest" not in _upgrade_section()



def install(tmp_path, monkeypatch, platform_sha, *extra) -> dict:
    """Run the installer once against the disposable tree that the calls of a test share.

    The tree is built on the first call only, so every later call finds exactly
    what the previous ones left, a removed runtime lock included.  The stand-in
    attestor accepts any payload: to make a release look bad, a test tampers
    with ``pair-manifest.json`` (which the installer re-checks) or replaces the
    attestor.
    """
    source_root = tmp_path / "jax-pairs"
    source = source_root / "first"
    root = tmp_path / "office-pairs"
    selection = root / "platform-pair-selection.json"
    helper = root / "libexec/pair_artifact_readiness.py"
    if not source_root.exists():
        source.mkdir(parents=True)
        (source / "pair-manifest.json").write_text('{"fixture":true}\n', encoding="utf-8")
        (source / "payload").write_text("first release", encoding="utf-8")
        (source / "payload-link").symlink_to("payload")
        (root / "releases").mkdir(parents=True)
        helper.parent.mkdir()
        helper.write_text("def verify(*args, **kwargs): pass\n", encoding="utf-8")
        (root / ".runtime.lock").touch()
    spec = importlib.util.spec_from_file_location("office_pair_install_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", root)
    monkeypatch.setattr(module, "SOURCE_ROOT", source_root)
    monkeypatch.setattr(module, "SELECTION", selection)
    monkeypatch.setattr(module, "HELPER", helper)
    if "--stage-only" in extra:

        def refuse(_unit):
            raise AssertionError("stage-only must not require inactive units")
        monkeypatch.setattr(module, "inactive", refuse)
    else:
        monkeypatch.setattr(module, "inactive", lambda _unit: None)
    monkeypatch.setattr(module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(module, "read_selection", lambda path=None: json.loads((path or selection).read_text()))
    manifest_digest = hashlib.sha256((source / "pair-manifest.json").read_bytes()).hexdigest()
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--source-release", str(source),
                                      "--expected-platform-sha", platform_sha,
                                      "--expected-jax-sha", "b" * 40,
                                      "--expected-manifest-sha256", manifest_digest, *extra])
    module.main()
    return {"root": root}


def test_office_pair_initial_install_is_idempotent_and_rejects_silent_upgrade(tmp_path, monkeypatch):
    root = install(tmp_path, monkeypatch, "a" * 40)["root"]
    selection = root / "platform-pair-selection.json"
    first_selection = selection.read_bytes()
    first_release = (root / "current").resolve(strict=True)
    assert (first_release / "payload").read_text() == "first release"
    assert (first_release / "payload-link").is_symlink()
    install(tmp_path, monkeypatch, "a" * 40)
    assert selection.read_bytes() == first_selection
    with pytest.raises(RuntimeError, match="upgrade requires"):
        install(tmp_path, monkeypatch, "c" * 40)
    assert selection.read_bytes() == first_selection
    assert (root / "current").resolve(strict=True) == first_release

    # A power cut after one of the two selector writes must be resumable.
    selection.unlink()
    install(tmp_path, monkeypatch, "a" * 40)
    assert json.loads(selection.read_text())["release"] == str(first_release)
    (root / "current").unlink()
    install(tmp_path, monkeypatch, "a" * 40)
    assert (root / "current").resolve(strict=True) == first_release

    selection.unlink()
    (root / "current").unlink()
    (root / ".current.new").symlink_to(Path("releases") / first_release.name)
    selection.with_name(".platform-pair-selection.new").write_bytes(first_selection)
    install(tmp_path, monkeypatch, "a" * 40)
    assert (root / "current").resolve(strict=True) == first_release
    assert selection.read_bytes() == first_selection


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


def test_stage_only_reports_an_existing_release_that_the_attestor_refuses(tmp_path, monkeypatch):
    first = install(tmp_path, monkeypatch, "a" * 40)
    install(tmp_path, monkeypatch, "b" * 40, "--stage-only")
    staged = first["root"] / "releases" / f"{'b'*40}-{'b'*40}"
    (staged / "tampered").write_text("", encoding="utf-8")
    # Like the real attestor, this one refuses with an exception type of its own.
    (first["root"] / "libexec/pair_artifact_readiness.py").write_text(
        "from pathlib import Path\n"
        "class Refusal(Exception):\n"
        "    pass\n"
        "def verify(release, **kwargs):\n"
        "    if (Path(release) / 'tampered').exists():\n"
        "        raise Refusal('pair artifact readiness: unsafe node')\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="staged pair differs") as failure:
        install(tmp_path, monkeypatch, "b" * 40, "--stage-only")
    assert "pair artifact readiness: unsafe node" in str(failure.value.__cause__)
    assert (staged / "tampered").exists()
    assert json.loads((staged / "pair-manifest.json").read_text()) == {"fixture": True}


def test_stage_only_reports_whether_it_copied_and_where(tmp_path, monkeypatch, capsys):
    first = install(tmp_path, monkeypatch, "a" * 40)
    release = first["root"] / "releases" / f"{'b'*40}-{'b'*40}"
    install(tmp_path, monkeypatch, "b" * 40, "--stage-only")
    install(tmp_path, monkeypatch, "b" * 40, "--stage-only")
    assert capsys.readouterr().out.splitlines()[-2:] == [f"Office pair staged {release}",
                                                        f"Office pair already staged {release}"]
