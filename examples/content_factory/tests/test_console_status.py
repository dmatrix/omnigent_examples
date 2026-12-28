"""Executable spec for the session-status vocabulary in ``console/state.py``.

Omnigent types a session status as::

    Literal["idle", "launching", "running", "waiting", "failed"]

The console used to ask ``status not in ("idle", "ready", "completed", "")``,
an allowlist in which only ``"idle"`` is actually a session status --
``"ready"`` and ``"completed"`` are *turn* statuses and never appear in this
field. So **``"failed"`` fell through as "busy"**, with three consequences:

* ``can_start`` returned ``False`` for good, leaving Run Cycle greyed out with
  a bare ``status failed`` as the only clue;
* the in-flight slot was never released, so even the 900s timeout was the only
  way back;
* once the animated belt existed, it ran at full pitch as though a cycle were
  live, on a session that had died.

These tests pin the vocabulary down, and the matrix below is the whole
contract. Run it either way::

    python examples/content_factory/tests/test_console_status.py
    pytest examples/content_factory/tests/

Stdlib only; no server is contacted.
"""

from __future__ import annotations

import importlib.util
import sys
import threading
from pathlib import Path

EXAMPLE_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = EXAMPLE_ROOT / "console"

# state.py imports its sibling `omni` by plain name, the way Streamlit runs it.
if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


state = _load(CONSOLE / "state.py", "state_under_test")

#: ``status -> (is_busy, is_blocked, has_failed)``. Every status Omnigent can
#: report, plus the empty string a never-run session has.
MATRIX = {
    "": (False, False, False),
    "idle": (False, False, False),
    "launching": (True, True, False),
    "running": (True, True, False),
    "waiting": (False, True, False),
    "failed": (False, False, True),
}


class _Cfg:
    """The two fields ``can_start`` reads."""

    in_flight_timeout_s = 900


def _runtime():
    """A ConsoleRuntime without touching the network.

    ``__init__`` only constructs an ``Omni`` (which does no I/O until a call),
    so this is safe and keeps the test free of a fake client.
    """
    runtime = object.__new__(state.ConsoleRuntime)
    runtime.cfg = _Cfg()
    # A dict, not a scalar: claims are per slug now, so one cycle on one slug
    # no longer disables Run for every other slug.
    runtime.in_flight = {}
    runtime.lock = threading.Lock()
    return runtime


def test_the_whole_status_matrix():
    for status, (busy, blocked, failed) in MATRIX.items():
        assert state.is_busy(status) is busy, f"{status!r} busy"
        assert state.is_blocked(status) is blocked, f"{status!r} blocked"
        assert state.has_failed(status) is failed, f"{status!r} failed"


def test_failed_is_terminal_not_busy():
    """The regression. A dead turn must not look like a live one."""
    assert not state.is_busy("failed")
    assert not state.is_blocked("failed")


def test_run_cycle_is_available_after_a_failed_turn():
    """The user-visible symptom: the button stayed disabled for good."""
    assert _runtime().can_start(0, "failed") is True


def test_run_cycle_blocked_while_working_or_parked():
    runtime = _runtime()
    for status in ("launching", "running", "waiting"):
        assert runtime.can_start(0, status) is False, status


def test_run_cycle_blocked_by_an_open_gate_whatever_the_status():
    runtime = _runtime()
    for status in MATRIX:
        assert runtime.can_start(1, status) is False, status


def test_unknown_status_degrades_to_not_working():
    """Vocabulary drift must not brick the button or lie with the animation.

    An unrecognised status is treated as idle rather than busy; the in-flight
    token under the lock remains the real double-run guard.
    """
    assert state.is_busy("teleporting") is False
    assert state.is_blocked("teleporting") is False
    assert _runtime().can_start(0, "teleporting") is True


def test_in_flight_token_still_guards_a_double_run():
    """Loosening can_start is only safe because this guard is independent."""
    runtime = _runtime()
    assert runtime.can_start(0, "idle") is True
    runtime.in_flight = {"": state.InFlight(token="t")}
    assert runtime.can_start(0, "idle") is False


def test_a_claim_on_one_slug_does_not_block_another():
    """The point of making claims per-slug.

    One shared slot meant a cycle on slug A disabled Run for every slug, which
    is exactly what fan-out must not do.
    """
    runtime = _runtime()
    assert runtime.claim_cycle("alpha") is not None
    assert runtime.claim_cycle("alpha") is None, "re-claiming one slug must fail"
    assert runtime.can_start(0, "idle", slug="alpha") is False
    assert runtime.can_start(0, "idle", slug="bravo") is True
    assert runtime.claim_cycle("bravo") is not None


def test_releasing_one_slug_leaves_the_others_claimed():
    runtime = _runtime()
    runtime.claim_cycle("alpha")
    runtime.claim_cycle("bravo")
    runtime.release_cycle("alpha")
    assert runtime.can_start(0, "idle", slug="alpha") is True
    assert runtime.can_start(0, "idle", slug="bravo") is False


def test_a_gate_count_for_this_slug_still_blocks_it():
    """``pending_gates`` is now this slug's count, not the fleet's -- a cost
    card on another session must not brick every slug's Run button."""
    runtime = _runtime()
    assert runtime.can_start(1, "idle", slug="alpha") is False
    assert runtime.can_start(0, "idle", slug="alpha") is True


def test_busy_and_terminal_do_not_overlap():
    assert not set(state.BUSY_STATUSES) & set(state.TERMINAL_STATUSES)
    assert not set(state.WAITING_STATUSES) & set(state.TERMINAL_STATUSES)


def test_matrix_covers_omnigents_whole_vocabulary():
    """If Omnigent adds a status, this test is where it should be noticed."""
    declared = set(state.BUSY_STATUSES) | set(state.WAITING_STATUSES) | set(
        state.TERMINAL_STATUSES)
    assert declared == set(MATRIX)


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok   {name}")
            except AssertionError as exc:
                failures += 1
                print(f"  FAIL {name}: {exc}")
    print(f"\n{'FAILED' if failures else 'all passed'} ({failures} failure(s))")
    raise SystemExit(1 if failures else 0)
