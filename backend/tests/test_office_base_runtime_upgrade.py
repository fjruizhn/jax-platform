"""The base installer replaces the whole Office runtime in an `upgrade` phase (OP 531)."""
from pathlib import Path
import re


REPO = Path(__file__).resolve().parents[2]
INSTALLER = REPO / "ops/virtualoffice/install-office-base-runtime.sh"
READINESS = REPO / "ops/virtualoffice/office-base-artifact-readiness.sh"
NEW = {"activate-office-pair-release.sh": "/usr/local/libexec/axioma-office-pair-activate",
       "office-db-backup.py": "/usr/local/libexec/axioma-office-db-backup"}
# Installed after the phase branches, so every phase (the upgrade included) replaces it.
READINESS_DEST = "/usr/local/libexec/axioma-office-base-artifact-readiness"
# The upgrade never replaces these: the compose file and the database unit belong
# to the database phase, which runs with the container stopped, and the runtime
# lock is created once and never replaced.
NOT_REPLACED_BY_UPGRADE = {
    "/etc/axioma-office/mariadb/compose.yml",
    "/etc/systemd/system/axioma-office-database.service",
    "/opt/axioma-office-pair/.runtime.lock",
}


def _installed(text):
    """Destinations of the file installs in ``text`` (directory creation excluded)."""
    return set(re.findall(r"^ *install -o root -g root -m [0-7]{4} \S+ (\S+)$", text, re.M))


def _upgrade_branch(installer):
    """The installer split around the ``elif [[ $phase == upgrade ]]`` branch."""
    assert "elif [[ $phase == upgrade ]]; then\n" in installer
    before, rest = installer.split("elif [[ $phase == upgrade ]]; then\n", 1)
    upgrade, after = rest.split("\n  else\n", 1)
    return before, upgrade, after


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


def test_upgrade_refuses_while_the_api_or_the_migrator_runs():
    upgrade = _upgrade_branch(INSTALLER.read_text(encoding="utf-8"))[1]
    guard = ("if systemctl is-active --quiet axioma-office-backend.service || "
             "systemctl is-active --quiet axioma-office-migrate.service; then\n"
             "      echo 'stop the Office API and migrator before replacing the runtime' >&2; exit 1\n"
             "    fi\n")
    assert guard in upgrade
    # Nothing is replaced before the guard has let the phase through.
    assert upgrade.index(guard) < upgrade.index("install -o root")


def test_upgrade_replaces_every_non_database_file_and_reruns_the_os_provisioner():
    before, upgrade, after = _upgrade_branch(INSTALLER.read_text(encoding="utf-8"))
    assert re.search(r"^ */usr/local/libexec/axioma-office-provision-os-users$", upgrade, re.M)
    assert _installed(upgrade) | {READINESS_DEST} == (
        _installed(before) | _installed(after)) - NOT_REPLACED_BY_UPGRADE


def test_readiness_inner_condition_includes_upgrade():
    # The bare "$phase == services || $phase == upgrade" that
    # test_readiness_treats_upgrade_like_services asserts also occurs inside the
    # outer condition, so it cannot fail on its own.  Pin the inner `if` itself:
    # it is what makes the upgrade check the API unit and the runtime environment.
    readiness = READINESS.read_text(encoding="utf-8")
    assert "if [[ $phase == services || $phase == upgrade ]]; then" in readiness
