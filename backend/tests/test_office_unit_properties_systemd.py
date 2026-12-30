"""The manager's answers that the Office activator relies on, read from the real systemd.

``ops/virtualoffice/activate-office-pair-release.sh`` stops the mail timer first and
then the API services, and reads ``ActiveState``, ``SubState``, ``MainPID`` and ``Result``
of each unit before it goes on.  Its test double answered a ``MainPID`` of ``0`` for
every unit.  systemd answers an *empty* value for a unit without a main process of its
own, a timer for one: on 2026-12-30 the first real activation refused to stop the mail
timer because of that difference, with 134 tests green (OP 531).

These tests read the manager itself, the one of CI and of production, and one of them
puts the end-to-end suite's own double to the same question, so that the double cannot
drift away from the manager again.  They fail, they never skip: a host without systemd
cannot say whether the activator's contract holds.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

SYSTEMCTL = "/usr/bin/systemctl"
# Shipped with systemd on every Debian and Ubuntu host, CI runners included.
STOCK_TIMER = "systemd-tmpfiles-clean.timer"
STOCK_RUNNING_SERVICE = "systemd-journald.service"


def show(unit: str, prop: str) -> str:
    result = subprocess.run(
        [SYSTEMCTL, "show", "--value", f"--property={prop}", unit],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, f"systemctl show {prop} of {unit} failed: {result.stderr.strip()}"
    return result.stdout.rstrip("\n")


def test_a_timer_answers_an_empty_main_pid() -> None:
    # A timer has no process of its own: the manager answers nothing, not 0.
    assert show(STOCK_TIMER, "ActiveState") in {"active", "inactive"}, "the stock timer is not loaded"
    assert show(STOCK_TIMER, "MainPID") == ""


def test_the_double_of_the_end_to_end_suite_answers_what_the_manager_answers(tmp_path: Path) -> None:
    # The defect of 2026-12-30 stayed green through every test because the double answered a
    # MainPID of 0 where the manager answers nothing.  The double is taken from the end-to-end
    # suite itself, never copied here, and asked the way the activator asks.
    from tests.test_office_pair_activation_e2e import FAKE_SYSTEMCTL

    double = tmp_path / "systemctl"
    double.write_text(FAKE_SYSTEMCTL, encoding="utf-8")
    double.chmod(0o755)
    environment = {
        **os.environ,
        "JAX_OFFICE_PAIR_TEST_STATE": str(tmp_path / "state"),
        "JAX_OFFICE_PAIR_TEST_CALLS": str(tmp_path / "calls"),
        "JAX_OFFICE_PAIR_TEST_ENVLOG": str(tmp_path / "envlog"),
    }
    # The stock timer and the mail timer of the Office, loaded or not on this host.
    for unit in (STOCK_TIMER, "axioma-office-delivery.timer"):
        answered = subprocess.run(
            [str(double), "show", "--value", "--property=MainPID", unit],
            capture_output=True, text=True, timeout=30, env=environment,
        )
        assert answered.returncode == 0, answered.stderr
        assert answered.stdout.rstrip("\n") == show(unit, "MainPID") == "", unit


def test_a_running_service_answers_its_main_pid() -> None:
    # A service always answers a number: the PID while it runs, 0 once it stopped.
    assert show(STOCK_RUNNING_SERVICE, "ActiveState") == "active"
    assert show(STOCK_RUNNING_SERVICE, "MainPID").isdigit() and show(STOCK_RUNNING_SERVICE, "MainPID") != "0"


def test_every_unit_answers_the_four_properties_the_activator_reads() -> None:
    # Whichever its type or state, a unit answers the four reads without an error.
    for unit in (STOCK_TIMER, STOCK_RUNNING_SERVICE):
        assert show(unit, "ActiveState")
        assert show(unit, "SubState")
        assert show(unit, "Result") == "success"
