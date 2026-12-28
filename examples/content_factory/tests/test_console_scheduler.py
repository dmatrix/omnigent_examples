"""Executable spec for the fan-out scheduler -- ``ConsoleRuntime.pump``.

Streamlit has no background worker, so the scheduler runs inside the gates
fragment's 2s poll. Everything here follows from that:

* **It must be cheap.** ``pump`` makes no reads of its own; statuses and gate
  counts are handed to it by the poll that already fetched them. A test asserts
  that, because the moment it starts polling on its own the tick cost scales
  with the fleet.
* **It must be safe to call repeatedly, from several tabs.** Two tabs share one
  process and both poll. Per-slug claims are what make a second pump on the same
  tick a no-op rather than a double dispatch.
* **It must not hold the lock across HTTP.** Not directly testable here, but the
  failure cases below are what would expose a wrong lock scope as a hang.

Run it either way::

    python examples/content_factory/tests/test_console_scheduler.py
    pytest examples/content_factory/tests/

Stdlib only; no server, no Streamlit.
"""

from __future__ import annotations

import importlib.util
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


state = _load(CONSOLE / "state.py", "state_for_scheduler")
registry = _load(CONSOLE / "registry.py", "registry_for_scheduler")


class _Cfg:
    session_label_key = "console"
    agent_name = "content_factory"
    server_url = "http://127.0.0.1:7700"
    state_dir = Path("/nonexistent-for-tests")
    repo_root = Path("/nonexistent-for-tests")
    in_flight_timeout_s = 900
    max_parallel = 3
    max_articles_per_day = 5

    @property
    def session_cache(self):
        return self.state_dir / "session.json"

    @property
    def session_registry(self):
        return self.state_dir / "sessions.json"

    def labels_for(self, slug):
        return {"console": self.agent_name, "slug": slug} if slug else {"console": self.agent_name}


class _Omni:
    """Counts every call, so a test can assert the pump reads nothing."""

    def __init__(self, *, fail_send: set[str] | None = None) -> None:
        self.sent: list[tuple[str, str]] = []
        self.created: list[str] = []
        self.calls: list[str] = []
        self.fail_send = fail_send or set()

    def send_message(self, session_id, text):
        self.calls.append("send_message")
        if session_id in self.fail_send:
            raise state.OmniError(f"send failed for {session_id}")
        self.sent.append((session_id, text))
        return {}

    def get(self, session_id, **_kw):
        self.calls.append("get")
        return {"session_id": session_id, "archived": False}

    def list_sessions(self, **_kw):
        self.calls.append("list_sessions")
        return []

    def list_items(self, *_a, **_kw):
        self.calls.append("list_items")
        return []


def _runtime(*, queue=None, sessions=None, fail_send=None, cfg=None):
    rt = object.__new__(state.ConsoleRuntime)
    rt.cfg = cfg or _Cfg()
    rt.omni = _Omni(fail_send=fail_send)
    rt.registry = registry.Registry()
    rt.in_flight = {}
    rt.lock = threading.Lock()
    rt.last_error = ""
    rt.statuses = {}
    rt.gate_counts = {}
    rt.last_admission_note = ""
    rt.save_registry = lambda: None
    for slug, sid in (sessions or {}).items():
        rt.registry.assign(slug, sid)
    rt.registry.queue = list(queue or [])
    # Creating a session is the one thing the pump does that needs the server;
    # stub it so these tests stay offline.
    rt.create_session = lambda slug="": _created(rt, slug)
    return rt


def _created(rt, slug):
    sid = f"s-{slug}"
    rt.omni.created.append(slug)
    rt.registry.assign(slug, sid)
    return sid


def _msg(slug: str, token: str = "") -> str:
    """The pump passes its own claim token through, so it lands in the
    transcript and a duplicate dispatch is visible there."""
    assert token, "the pump must hand its claim token to the message builder"
    return f"run {slug} [cycle-token: {token}]"


# -- the concurrency cap ---------------------------------------------------


def test_five_queued_slugs_start_exactly_three():
    rt = _runtime(queue=["a", "b", "c", "d", "e"])
    started = rt.pump(_msg, shipped_today=0)
    assert started == ["a", "b", "c"]
    assert len(rt.omni.sent) == 3
    assert rt.registry.queue == ["d", "e"]


def test_a_second_pump_on_the_same_tick_starts_nothing_more():
    """The cap is a cap, not a per-call budget."""
    rt = _runtime(queue=["a", "b", "c", "d"])
    rt.pump(_msg, shipped_today=0)
    assert rt.pump(_msg, shipped_today=0) == []
    assert len(rt.omni.sent) == 3


def test_two_tabs_pumping_the_same_tick_send_once_per_slug():
    """Both tabs share one runtime; per-slug claims are what deduplicate."""
    rt = _runtime(queue=["a", "b"])
    first = rt.pump(_msg, shipped_today=0)
    second = rt.pump(_msg, shipped_today=0)
    assert sorted(first) == ["a", "b"]
    assert second == []
    sent_for_a = [s for _sid, s in rt.omni.sent if s.startswith("run a ")]
    assert len(sent_for_a) == 1, "slug a must be dispatched exactly once"


def test_a_fourth_slug_starts_only_after_one_finishes():
    rt = _runtime(queue=["a", "b", "c", "d"])
    rt.pump(_msg, shipped_today=0)
    assert rt.registry.queue == ["d"]
    # Still mid-article: idle but the backlog is not PUBLISHED.
    rt.reconcile({"a": "idle"}, {}, {"a": False})
    assert rt.pump(_msg, shipped_today=0) == []
    # Now genuinely done.
    rt.reconcile({"a": "idle"}, {}, {"a": True})
    assert rt.pump(_msg, shipped_today=0) == ["d"]


def test_a_slug_parked_on_a_gate_keeps_its_slot():
    rt = _runtime(queue=["a", "b", "c", "d"])
    rt.pump(_msg, shipped_today=0)
    rt.reconcile({"a": "idle", "b": "idle", "c": "idle"}, {"a": 1}, {})
    assert rt.pump(_msg, shipped_today=0) == [], "a parked slug is not done"


# -- the article ceiling (relocated from publish_gate R3) -------------------


def test_the_article_ceiling_stops_dispatch_and_says_so():
    rt = _runtime(queue=["a", "b"])
    assert rt.pump(_msg, shipped_today=5) == []
    assert "Article ceiling reached" in rt.last_admission_note
    assert rt.registry.queue == ["a", "b"], "queued, not discarded"


def test_the_ceiling_can_allow_fewer_slugs_than_slots():
    rt = _runtime(queue=["a", "b", "c"])
    started = rt.pump(_msg, shipped_today=4)
    assert started == ["a"], "one article left today, so one slug starts"


# -- cost of a tick ---------------------------------------------------------


def test_pump_makes_no_reads_of_its_own():
    """It is called every 2s. If it starts polling, the tick cost scales with
    the fleet and the gate panel gets slower for every slug added."""
    rt = _runtime(queue=["a", "b", "c"])
    rt.pump(_msg, shipped_today=0)
    assert "get" not in rt.omni.calls, "statuses come from the poll, not from here"
    assert "list_items" not in rt.omni.calls, "transcripts are never read to dispatch"
    # One list_sessions for the whole dispatch is allowed -- it is the label
    # search that recovers a slug whose registry entry was lost. N of them is
    # not: that is what this count pins.
    assert rt.omni.calls.count("list_sessions") == 1
    assert rt.omni.calls.count("send_message") == 3


# -- failure handling -------------------------------------------------------


def test_a_failing_dispatch_keeps_its_place_and_releases_its_claim():
    rt = _runtime(queue=["a", "b"], fail_send={"s-a"})
    assert rt.pump(_msg, shipped_today=0) == []
    assert rt.registry.queue[0] == "a", "a transient failure keeps its place"
    assert rt.in_flight.get("a") is None, "a failed claim must not pin the slot"
    assert rt.registry.attempts["a"] == 1


def test_a_slug_that_keeps_failing_is_given_up_on_not_respun():
    rt = _runtime(queue=["a"], fail_send={"s-a"})
    for _ in range(registry.MAX_ATTEMPTS):
        rt.pump(_msg, shipped_today=0)
        rt.in_flight.clear()      # the claim ages out between polls
    assert "a" in rt.registry.failed
    assert rt.registry.queue == []
    assert rt.pump(_msg, shipped_today=0) == []


def test_one_slugs_failure_does_not_strand_the_whole_queue():
    """It breaks out of this tick, but the next tick must make progress."""
    rt = _runtime(queue=["a", "b"], fail_send={"s-a"})
    rt.pump(_msg, shipped_today=0)
    rt.in_flight.clear()
    rt.registry.retry("a")
    rt.registry.failed.clear()
    rt.registry.queue = ["b", "a"]
    assert rt.pump(_msg, shipped_today=0)[0] == "b"


# -- reconciliation ---------------------------------------------------------


def test_reconcile_releases_only_published_slugs():
    rt = _runtime(sessions={"a": "s-a", "b": "s-b"})
    freed = rt.reconcile({"a": "idle", "b": "idle"}, {}, {"a": True, "b": False})
    assert freed == ["a"]
    assert "a" not in rt.registry.sessions
    assert rt.registry.session_for("b") == "s-b"


def test_a_failed_session_frees_its_slot_and_is_recorded_not_requeued():
    """The gap a live run exposed.

    Three sessions failed at startup because a stale agent spec passed an
    argument the policy no longer accepted. PUBLISHED never arrived for any of
    them, so ``finished_slugs`` kept all three slots held and the queue could
    not advance -- the only way out was editing the registry by hand.
    """
    rt = _runtime(sessions={"a": "s-a", "b": "s-b"}, queue=["c"])
    freed = rt.reconcile({"a": "failed", "b": "idle"}, {}, {"b": False})
    assert freed == ["a"]
    assert "a" not in rt.registry.sessions, "a dead session must not hold a slot"
    assert "a" in rt.registry.failed, "and must stay visible, not vanish"
    # Recorded, not requeued: it takes a human deciding to retry.
    assert "a" not in rt.registry.queue
    assert rt.registry.enqueue(["a"]) == []


def test_a_freed_failure_slot_lets_the_queue_advance():
    rt = _runtime(sessions={"a": "s-a", "b": "s-b", "c": "s-c"}, queue=["d"],
                  cfg=_Cfg())
    rt.reconcile({"a": "running", "b": "running", "c": "running"}, {}, {})
    assert rt.pump(_msg, shipped_today=0) == [], "all three slots busy"
    rt.reconcile({"a": "failed", "b": "running", "c": "running"}, {}, {})
    assert rt.pump(_msg, shipped_today=0) == ["d"]


def test_reconcile_records_the_view_the_pump_will_use():
    rt = _runtime(sessions={"a": "s-a"})
    rt.reconcile({"a": "running"}, {"a": 0}, {})
    assert rt.statuses == {"a": "running"}
    assert rt.free_slots() == rt.cfg.max_parallel - 1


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
