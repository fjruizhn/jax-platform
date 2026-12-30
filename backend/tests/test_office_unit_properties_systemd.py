"""The manager's answers that the Office activator relies on, read from the real systemd.

``ops/virtualoffice/activate-office-pair-release.sh`` stops the mail timer first and
then the API services, and reads ``ActiveState``, ``SubState``, ``MainPID`` and ``Result``
of each unit before it goes on.  Its test double answered a ``MainPID`` of ``0`` for
every unit.  systemd answers an *empty* value for a unit without a main process of its
own, a timer for one: on 2026-12-30 the first real activation refused to stop the mail
timer because of that difference, with 134 tests green (OP 531).

These tests read the manager itself, the one of CI and of production, so that the
double cannot drift away from it again.  They fail, they never skip: a host without
systemd cannot say whether the activator's contract holds.
"""
from __future__ import annotations

import subprocess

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
