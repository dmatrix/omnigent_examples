"""Executable spec for which session the console attaches to.

**The bug this pins down.** ``find_session`` took the first row the server
returned that carried the console label, with no ordering guarantee, and
``create_session`` left the session it replaced still carrying that label. So
"Start a fresh session" accumulated labelled sessions, and the console and
``factory status`` could pick different ones. In a live debugging session five
sessions shared the label: the CLI reported an idle one running an old agent
spec while the browser drove a live one that was working correctly. Every
conclusion drawn from the CLI's session was about a transcript nobody was
using.

Two rules fix it, and both are tested here:

* **Newest unarchived wins**, in the console and in the launcher, so the two can
  never disagree.
* **Creating a session retires the one it replaces** -- except one with a gate
  still open, which belongs to the operator to answer rather than to us to hide.

Run it either way::

    python examples/content_factory/tests/test_console_session.py
    pytest examples/content_factory/tests/

Stdlib only; no server is contacted.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import threading
from pathlib import Path

EXAMPLE_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = EXAMPLE_ROOT / "console"
if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


state = _load(CONSOLE / "state.py", "state_for_session")
registry = _load(CONSOLE / "registry.py", "registry_for_session")


class _Cfg:
    session_label_key = "console"
    agent_name = "content_factory"
    state_dir = Path("/nonexistent-for-tests")

    @property
    def session_cache(self) -> Path:
        return self.state_dir / "session.json"


class _Omni:
    """Records archive calls; serves a fixed session list."""

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.archived: list[str] = []

    def list_sessions(self, **_kwargs) -> list[dict]:
        return list(self.rows)

    def archive_session(self, session_id: str) -> dict:
        self.archived.append(session_id)
        for row in self.rows:
            if row.get("session_id") == session_id:
                row["archived"] = True
        return {}


def _runtime(rows: list[dict]):
    rt = object.__new__(state.ConsoleRuntime)
    rt.cfg = _Cfg()
    rt.omni = _Omni(rows)
    # ``registry`` replaces the single session id, and ``session_id`` is now a
    # property over it -- so it must exist before anything touches the alias.
    rt.registry = registry.Registry()
    rt.in_flight = {}
    rt.lock = threading.Lock()
    rt.last_error = ""
    rt.archived_on_create = []
    rt.kept_on_create = []
    rt.save_registry = lambda: None
    return rt


def _row(sid, created, *, archived=False, gates=0, label="content_factory",
         status=""):
    #: ``status`` defaults to ``""`` -- a session that has never run -- which is
    #: TERMINAL, so every pre-existing row stays retirable and the cases below
    #: that predate the status check keep meaning what they meant.
    return {"session_id": sid, "created_at": created, "archived": archived,
            "pending_elicitations_count": gates, "status": status,
            "labels": {"console": label} if label else {}}


#: Deliberately NOT in creation order: the server gives no ordering guarantee,
#: and relying on one is the original bug.
ROWS = [
    _row("old-failed", 100),
    _row("newest-live", 300, gates=1),
    _row("middle", 200),
]


# ── newest wins ────────────────────────────────────────────────────────────


def test_labelled_returns_newest_first():
    rt = _runtime(ROWS)
    assert [r["session_id"] for r in rt._labelled(ROWS)] == [
        "newest-live", "middle", "old-failed"]


def test_find_session_picks_the_newest_not_the_first_returned():
    """The regression. ``old-failed`` is listed first and must not win."""
    rt = _runtime(ROWS)
    rt._write_session_cache = lambda _sid: None
    assert rt.find_session() == "newest-live"


def test_archived_sessions_are_never_chosen():
    rows = [_row("live", 100), _row("newer-but-archived", 500, archived=True)]
    rt = _runtime(rows)
    rt._write_session_cache = lambda _sid: None
    assert rt.find_session() == "live"


def test_other_agents_labels_are_ignored():
    rows = [_row("ours", 100), _row("theirs", 900, label="something_else")]
    rt = _runtime(rows)
    rt._write_session_cache = lambda _sid: None
    assert rt.find_session() == "ours"


def test_unlabelled_sessions_are_ignored():
    rows = [_row("ours", 100), _row("bare", 900, label=None)]
    rt = _runtime(rows)
    rt._write_session_cache = lambda _sid: None
    assert rt.find_session() == "ours"


def test_no_labelled_session_returns_empty_rather_than_guessing():
    rt = _runtime([_row("theirs", 900, label="other")])
    assert rt.find_session() == ""


def test_a_row_without_an_id_is_skipped():
    rows = [{"created_at": 999, "labels": {"console": "content_factory"}},
            _row("real", 100)]
    rt = _runtime(rows)
    rt._write_session_cache = lambda _sid: None
    assert rt.find_session() == "real"


# ── rivals ─────────────────────────────────────────────────────────────────


def test_rival_sessions_excludes_the_one_in_use():
    rt = _runtime(ROWS)
    rt.session_id = "newest-live"
    assert sorted(r["session_id"] for r in rt.rival_sessions()) == [
        "middle", "old-failed"]


def test_no_rivals_when_only_one_carries_the_label():
    rt = _runtime([_row("only", 100)])
    rt.session_id = "only"
    assert rt.rival_sessions() == []


# ── retiring the replaced session ──────────────────────────────────────────


def test_creating_a_session_archives_the_ones_it_replaces():
    rt = _runtime([_row("old-a", 100), _row("old-b", 200), _row("fresh", 300)])
    archived, kept = rt._retire_previous("fresh")
    assert sorted(archived) == ["old-a", "old-b"]
    assert kept == []
    assert "fresh" not in rt.omni.archived


def test_a_session_with_an_open_gate_is_left_alone():
    """A parked card is the operator's to answer, not ours to hide."""
    rt = _runtime([_row("has-gate", 100, gates=2), _row("fresh", 300)])
    archived, kept = rt._retire_previous("fresh")
    assert archived == []
    assert kept == ["has-gate"]
    assert rt.omni.archived == []


def test_retiring_is_safe_when_there_is_nothing_to_retire():
    rt = _runtime([_row("fresh", 300)])
    assert rt._retire_previous("fresh") == ([], [])


def test_a_running_session_with_no_gate_yet_is_left_alone():
    """The bug this closes, and it bit in the single-session world.

    ``pending_elicitations_count`` is 0 for a session that is mid-turn but has
    not raised a gate yet, so the gate check alone did not spare it: pressing
    "Start a fresh session" in a second tab archived live work. A running
    session is busy whether or not it has asked anyone anything.
    """
    for status in ("running", "launching", "waiting"):
        rt = _runtime([_row("busy", 100, status=status), _row("fresh", 300)])
        archived, kept = rt._retire_previous("fresh")
        assert archived == [], f"{status} was archived"
        assert kept == ["busy"]
        assert rt.omni.archived == []


def test_an_idle_session_is_still_retired():
    """The status check must not make retirement a no-op."""
    rt = _runtime([_row("done", 100, status="idle"),
                   _row("broken", 150, status="failed"),
                   _row("fresh", 300)])
    archived, _kept = rt._retire_previous("fresh")
    assert sorted(archived) == ["broken", "done"]


def test_keep_accepts_a_set_so_a_whole_fleet_can_be_spared():
    """Fan-out keeps N sessions, not one. A bare str must still work."""
    rt = _runtime([_row("a", 100), _row("b", 200), _row("c", 300)])
    archived, _kept = rt._retire_previous({"a", "b"})
    assert archived == ["c"]


# ── the launcher must agree with the console ───────────────────────────────


def _session_line(payload: dict) -> str:
    """Run the launcher's own session_line python, on a synthetic payload.

    Extracted and executed verbatim rather than reimplemented: the point is
    that the shell script and ``find_session`` agree, so a paraphrase here
    would test nothing.
    """
    script = (CONSOLE / "factory").read_text(encoding="utf-8")
    body = re.search(r"api \"/v1/sessions\?limit=100\" \| python3 -c '\n(.*?)\n' 2>/dev/null",
                     script, re.S)
    assert body, "could not extract session_line's python"
    return subprocess.run(
        [sys.executable, "-c", body.group(1)],
        input=json.dumps(payload), capture_output=True, text=True, check=True,
    ).stdout.strip()


def test_the_launcher_reports_the_same_session_the_console_uses():
    """The exact disagreement that sent the whole investigation sideways."""
    rt = _runtime(ROWS)
    rt._write_session_cache = lambda _sid: None
    chosen = rt.find_session()
    line = _session_line({"data": ROWS})
    assert line.startswith(chosen), f"launcher said {line!r}, console chose {chosen!r}"


def test_the_launcher_flags_extra_labelled_sessions():
    line = _session_line({"data": ROWS})
    assert "+2 other labelled session(s)" in line


def test_the_launcher_ignores_archived_sessions():
    rows = [_row("live", 100), _row("newer-but-archived", 500, archived=True)]
    line = _session_line({"data": rows})
    assert line.startswith("live")
    assert "other labelled" not in line


def test_the_launcher_says_so_when_there_is_no_session():
    assert "none yet" in _session_line({"data": []})


def test_the_launcher_reports_pending_gates():
    line = _session_line({"data": [_row("solo", 100, gates=3)]})
    assert "pending gates: 3" in line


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
