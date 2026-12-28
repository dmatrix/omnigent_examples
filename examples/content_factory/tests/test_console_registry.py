"""Executable spec for ``console/registry.py`` -- the fleet and its two caps.

The console used to hold one session id. Running several slugs at once needs a
map from slug to session plus a queue, and two limits that are easy to confuse:

* **concurrency** -- how many slugs run at the same time (``free_slots``);
* **articles per day** -- how many distinct articles may ship in a UTC day.

The second one used to be ``publish_gate``'s ``max_articles_per_cycle``, rule
R3. It could not survive fan-out: every publish_gate record lives in per-session
``session_state``, so one session per slug means each session counts only its
own article and the ceiling never fires. Measured at a ceiling of 3, the fourth
article is DENIED sequentially and ALLOWED across four sessions. So it moved
here, where ``content_store.shipped_today`` counts receipts on disk and disk is
shared by every session.

The invariants worth pinning:

* **A corrupt cache degrades to "no cache", never to a crash.** It is read
  inside a 2s fragment.
* **A slug parked on a gate keeps its slot.** Parked is not done.
* **A slug is not finished until its backlog entry is PUBLISHED.** Idle-with-no-
  gate happens between every turn.
* **A failing dispatch keeps its place in line** until it has used its retries.

Run it either way::

    python examples/content_factory/tests/test_console_registry.py
    pytest examples/content_factory/tests/

Stdlib only; no server, no Streamlit, no disk except tmp.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path

EXAMPLE_ROOT = Path(__file__).resolve().parent.parent


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


reg_mod = _load(EXAMPLE_ROOT / "console" / "registry.py", "registry_under_test")


#: The same rule ``state.is_blocked`` applies, injected so this file needs no
#: import of ``state`` (which pulls in httpx).
def _is_blocked(status: str) -> bool:
    return status in ("launching", "running", "waiting")


class _Claim:
    """Stands in for ``state.InFlight``: all the scheduler reads is ``age()``."""

    def __init__(self, age: float) -> None:
        self._age = age

    def age(self) -> float:
        return self._age


def _reg(**kw):
    r = reg_mod.Registry()
    for slug, sid in (kw.get("sessions") or {}).items():
        r.assign(slug, sid)
    r.queue = list(kw.get("queue") or [])
    return r


# -- serialisation ---------------------------------------------------------


def test_round_trip_preserves_the_fleet_and_the_queue():
    r = _reg(sessions={"a": "s-a", "b": "s-b"}, queue=["c", "d"])
    back = reg_mod.from_payload(reg_mod.to_payload(r))
    assert back.session_for("a") == "s-a"
    assert back.session_for("b") == "s-b"
    assert back.queue == ["c", "d"]


def test_a_corrupt_registry_reads_as_empty_rather_than_raising():
    """It is read inside a 2s fragment; a raise there has no visible stack."""
    for junk in ("", "{", "[]", "null", '{"sessions": "not-a-dict"}'):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sessions.json"
            p.write_text(junk, encoding="utf-8")
            assert reg_mod.load(p).sessions == {}


def test_entries_missing_a_session_id_are_dropped_not_kept_empty():
    payload = {"sessions": {"a": {"session_id": ""}, "b": {"session_id": "s-b"}}}
    r = reg_mod.from_payload(payload)
    assert list(r.sessions) == ["b"]


def test_save_is_atomic_and_leaves_no_temp_file_behind():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "sessions.json"
        assert reg_mod.save(p, _reg(sessions={"a": "s-a"})) is True
        assert json.loads(p.read_text())["sessions"]["a"]["session_id"] == "s-a"
        assert list(Path(tmp).glob("*.tmp")) == []


def test_save_over_a_corrupt_file_recovers_it():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "sessions.json"
        p.write_text("{ truncated", encoding="utf-8")
        assert reg_mod.load(p).sessions == {}
        reg_mod.save(p, _reg(sessions={"a": "s-a"}))
        assert reg_mod.load(p).session_for("a") == "s-a"


# -- migration from the v1 pin ---------------------------------------------


def test_a_v1_pin_becomes_the_anchor_with_no_slug_bound():
    """Which slug the old session last ran is not recorded, so guessing is
    worse than leaving it unbound -- the gate-0/gate-1 re-approve path already
    recovers a session with no policy record."""
    r = reg_mod.migrate_from_pin({"session_id": "conv-legacy", "agent": "content_factory"})
    assert r.anchor == "conv-legacy"
    assert r.sessions == {}
    assert r.queue == []


def test_load_prefers_the_registry_and_ignores_the_pin():
    with tempfile.TemporaryDirectory() as tmp:
        reg_p, pin_p = Path(tmp) / "sessions.json", Path(tmp) / "session.json"
        pin_p.write_text(json.dumps({"session_id": "old"}), encoding="utf-8")
        reg_mod.save(reg_p, _reg(sessions={"a": "s-a"}))
        r = reg_mod.load(reg_p, pin_p)
        assert r.session_for("a") == "s-a"
        assert r.anchor == ""


def test_load_falls_back_to_the_pin_when_no_registry_exists():
    with tempfile.TemporaryDirectory() as tmp:
        reg_p, pin_p = Path(tmp) / "sessions.json", Path(tmp) / "session.json"
        pin_p.write_text(json.dumps({"session_id": "old"}), encoding="utf-8")
        assert reg_mod.load(reg_p, pin_p).anchor == "old"


# -- queue bookkeeping -----------------------------------------------------


def test_enqueue_skips_slugs_already_running_or_queued():
    r = _reg(sessions={"a": "s-a"}, queue=["b"])
    assert r.enqueue(["a", "b", "c"]) == ["c"]
    assert r.queue == ["b", "c"]


def test_enqueue_reports_what_it_actually_added():
    """The caller shows this to the operator, so it must not over-claim."""
    r = _reg(sessions={"a": "s-a"})
    assert r.enqueue(["a"]) == []


def test_a_failing_dispatch_keeps_its_place_until_retries_run_out():
    r = _reg(queue=["a", "b"])
    assert r.record_failure("a", "boom") is False
    assert r.queue == ["a", "b"], "a transient error must not cost its place"
    assert r.record_failure("a", "boom") is False
    assert r.record_failure("a", "boom") is True
    assert r.queue == ["b"]
    assert r.failed["a"] == "boom"


def test_a_given_up_slug_is_not_silently_requeued():
    r = _reg()
    for _ in range(reg_mod.MAX_ATTEMPTS):
        r.record_failure("a", "boom")
    assert r.enqueue(["a"]) == [], "a failed slug must stay visible, not respin"
    r.retry("a")
    assert r.queue == ["a"]


def test_assigning_a_session_clears_a_previous_failure():
    r = _reg()
    r.record_failure("a", "boom")
    r.assign("a", "s-a")
    assert r.attempts.get("a") is None


def test_slug_of_reverses_the_lookup():
    """A gate card knows its session; routing its revision needs the slug."""
    r = _reg(sessions={"a": "s-a", "b": "s-b"})
    assert r.slug_of("s-b") == "b"
    assert r.slug_of("nope") == ""


# -- slots -----------------------------------------------------------------


def test_a_running_slug_holds_a_slot():
    r = _reg(sessions={"a": "s-a"})
    assert reg_mod.live_slugs(r, {"a": "running"}, {}, is_blocked=_is_blocked) == ["a"]


def test_a_slug_parked_on_a_gate_holds_its_slot():
    """Parked is not done: the article is half-finished."""
    r = _reg(sessions={"a": "s-a"})
    live = reg_mod.live_slugs(r, {"a": "idle"}, {"a": 1}, is_blocked=_is_blocked)
    assert live == ["a"]


def test_a_just_dispatched_slug_holds_its_slot_before_the_server_catches_up():
    """Otherwise one poll dispatches the cap twice: the session still reads
    idle for the ~2s before it reports running."""
    r = _reg(sessions={"a": "s-a"})
    live = reg_mod.live_slugs(
        r, {"a": ""}, {}, is_blocked=_is_blocked,
        in_flight={"a": _Claim(1.0)}, in_flight_timeout_s=900)
    assert live == ["a"]


def test_a_stale_claim_frees_its_slot():
    r = _reg(sessions={"a": "s-a"})
    live = reg_mod.live_slugs(
        r, {"a": "idle"}, {}, is_blocked=_is_blocked,
        in_flight={"a": _Claim(901.0)}, in_flight_timeout_s=900)
    assert live == []


def test_idle_with_no_gate_is_not_finished_until_the_backlog_says_so():
    """A session goes idle between every turn. Only PUBLISHED means done."""
    r = _reg(sessions={"a": "s-a"})
    assert reg_mod.finished_slugs(
        r, {"a": "idle"}, {}, is_blocked=_is_blocked,
        terminal_backlog={"a": False}) == []
    assert reg_mod.finished_slugs(
        r, {"a": "idle"}, {}, is_blocked=_is_blocked,
        terminal_backlog={"a": True}) == ["a"]


def test_a_published_slug_still_holding_a_gate_is_not_finished():
    r = _reg(sessions={"a": "s-a"})
    assert reg_mod.finished_slugs(
        r, {"a": "idle"}, {"a": 1}, is_blocked=_is_blocked,
        terminal_backlog={"a": True}) == []


# -- admission: the two caps ------------------------------------------------


def test_admit_respects_the_concurrency_cap():
    r = _reg(queue=["a", "b", "c", "d", "e"])
    allowed, _note = reg_mod.admit(
        r, free_slots=3, shipped_today=0, max_articles_per_day=5)
    assert allowed == ["a", "b", "c"]


def test_admit_returns_nothing_and_says_why_when_slots_are_full():
    r = _reg(sessions={"a": "s-a"}, queue=["b"])
    allowed, note = reg_mod.admit(
        r, free_slots=0, shipped_today=0, max_articles_per_day=5, cap=3)
    assert allowed == []
    assert "No free slot" in note
    assert "cap 3 concurrent" in note
    assert "1 slug(s) queued" in note


def test_the_article_ceiling_blocks_dispatch_and_names_itself():
    """The relocated R3. The message must say ceiling, not concurrency --
    otherwise the operator reads the cap of 3 as a daily limit."""
    r = _reg(queue=["a"])
    allowed, note = reg_mod.admit(
        r, free_slots=3, shipped_today=5, max_articles_per_day=5)
    assert allowed == []
    assert "Article ceiling reached" in note
    assert "5 of 5" in note
    assert "concurrent" not in note


def test_the_ceiling_can_bite_before_the_slots_do():
    """Two slots free but only one article left today -> one slug starts."""
    r = _reg(queue=["a", "b", "c"])
    allowed, note = reg_mod.admit(
        r, free_slots=3, shipped_today=4, max_articles_per_day=5)
    assert allowed == ["a"]
    assert "1 article(s) left" in note


def test_an_empty_queue_admits_nothing_quietly():
    allowed, note = reg_mod.admit(
        _reg(), free_slots=3, shipped_today=0, max_articles_per_day=5)
    assert allowed == []
    assert note == ""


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
