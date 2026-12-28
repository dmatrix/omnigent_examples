"""Executable spec for the reject → hand-edit → resume loop.

Declining gate 1 is not the end of a draft's life; it is the start of a
hand-edit. But **nothing records that the decline happened**: the supervisor
leaves the entry at DRAFTED and stops, and ``publish_gate`` deliberately leaves
its approved-slug record untouched (``publish_gate.py`` — "a declined gate 1
leaves this record untouched"). So the console keeps its own receipt, and that
receipt is what joins up "I rejected it" → "I edited it" → "run it again".

Two invariants carry real risk if they break:

**The draft must be re-read from disk.** Step 9 of the workflow says so
explicitly; step 6 — the step a DRAFTED slug resumes at — did not, so a resume
could send the supervisor's stale in-context copy to the editor and the human's
edits would silently vanish. ``tests/test_read_artifact.py`` exists because that
exact class of bug shipped once already.

**``blog_writer`` must not rewrite a hand-edited draft.** Step 7 normally sends
editor feedback to ``blog_writer``, which re-stages a rewritten draft. On a
draft the human just edited, that replaces their words with the model's. The
resume instruction therefore cuts that loop: the editor still judges, but a
REVISE comes back to the human.

Run it either way::

    python examples/content_factory/tests/test_console_decline.py
    pytest examples/content_factory/tests/

Stdlib only; every case runs in a temporary state directory.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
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


state = _load(CONSOLE / "state.py", "state_for_decline")
cycle = _load(CONSOLE / "cycle.py", "cycle_for_decline")


class _Cfg:
    """Just the one path ``record_decline`` needs."""

    def __init__(self, root: Path) -> None:
        self.declined_gates_file = root / "declined_gates.json"


def _rows(status="DRAFTED", draft=True):
    return [{"slug": "contextual-policies", "status": status,
             "has_draft": draft, "has_social": False, "has_outline": True}]


# -- the receipt -----------------------------------------------------------


def test_a_decline_is_remembered():
    with tempfile.TemporaryDirectory() as tmp:
        cfg = _Cfg(Path(tmp))
        assert state.declined_gates(cfg) == {}, "nothing before the decline"
        state.record_decline(cfg, "contextual-policies", "GATE 1", "lede buries it")
        receipts = state.declined_gates(cfg)
        assert "contextual-policies" in receipts
        assert receipts["contextual-policies"]["reason"] == "lede buries it"
        assert receipts["contextual-policies"]["gate"] == "GATE 1"
        assert receipts["contextual-policies"]["declined_at"]


def test_several_slugs_can_sit_rejected_at_once():
    with tempfile.TemporaryDirectory() as tmp:
        cfg = _Cfg(Path(tmp))
        state.record_decline(cfg, "a", "GATE 1", "")
        state.record_decline(cfg, "b", "GATE 1", "")
        assert set(state.declined_gates(cfg)) == {"a", "b"}


def test_clearing_one_leaves_the_others():
    with tempfile.TemporaryDirectory() as tmp:
        cfg = _Cfg(Path(tmp))
        state.record_decline(cfg, "a", "GATE 1", "")
        state.record_decline(cfg, "b", "GATE 1", "")
        state.clear_decline(cfg, "a")
        assert set(state.declined_gates(cfg)) == {"b"}


def test_a_slugless_gate_leaves_no_receipt():
    """Not every gate is about an article -- a cost-budget ASK has no slug."""
    with tempfile.TemporaryDirectory() as tmp:
        cfg = _Cfg(Path(tmp))
        state.record_decline(cfg, "", "GATE 1", "nope")
        assert state.declined_gates(cfg) == {}


def test_a_corrupt_receipt_file_is_not_fatal():
    """A console that cannot start because of a cache file is worse than one
    that forgets a rejection."""
    with tempfile.TemporaryDirectory() as tmp:
        cfg = _Cfg(Path(tmp))
        cfg.declined_gates_file.write_text("{not json", encoding="utf-8")
        assert state.declined_gates(cfg) == {}
        state.record_decline(cfg, "a", "GATE 1", "")
        assert "a" in state.declined_gates(cfg)


def test_clearing_something_never_recorded_is_a_no_op():
    with tempfile.TemporaryDirectory() as tmp:
        cfg = _Cfg(Path(tmp))
        state.clear_decline(cfg, "ghost")
        assert state.declined_gates(cfg) == {}


# -- edit detection --------------------------------------------------------


def test_an_edit_is_detected():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        draft = root / "draft.md"
        draft.write_text("original text", encoding="utf-8")
        cfg = _Cfg(root)
        state.record_decline(cfg, "s", "GATE 1", "", draft_path=draft)
        receipt = state.declined_gates(cfg)["s"]
        assert state.draft_changed_since_decline(receipt) is False

        draft.write_text("the human's own rewritten lede", encoding="utf-8")
        assert state.draft_changed_since_decline(receipt) is True


def test_unknown_when_the_draft_cannot_be_stat_ed():
    """``None`` is a distinct answer from ``False``: the console must say "cannot
    tell" rather than assert "unchanged", which would argue the human out of a
    resume they should make."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        draft = root / "draft.md"
        draft.write_text("x", encoding="utf-8")
        cfg = _Cfg(root)
        state.record_decline(cfg, "s", "GATE 1", "", draft_path=draft)
        receipt = state.declined_gates(cfg)["s"]
        draft.unlink()
        assert state.draft_changed_since_decline(receipt) is None


def test_unknown_when_no_draft_path_was_recorded():
    with tempfile.TemporaryDirectory() as tmp:
        cfg = _Cfg(Path(tmp))
        state.record_decline(cfg, "s", "GATE 1", "")
        assert state.draft_changed_since_decline(
            state.declined_gates(cfg)["s"]) is None


def test_a_same_size_edit_is_still_detected():
    """mtime and size together, so a same-length rewrite is not missed."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        draft = root / "draft.md"
        draft.write_text("aaaa", encoding="utf-8")
        cfg = _Cfg(root)
        state.record_decline(cfg, "s", "GATE 1", "", draft_path=draft)
        receipt = state.declined_gates(cfg)["s"]
        import os, time
        time.sleep(0.01)
        draft.write_text("bbbb", encoding="utf-8")
        os.utime(draft, ns=(receipt["draft_at_decline"]["mtime_ns"],
                            receipt["draft_at_decline"]["mtime_ns"]))
        # Same size AND restored mtime is the pathological case; documented as
        # undetectable rather than silently claimed as handled.
        assert state.draft_changed_since_decline(receipt) is False


# -- the resume instruction ------------------------------------------------


def test_resume_mandates_the_disk_reread_by_name():
    """The silent-failure guard: "read what is on disk" is not an instruction a
    model reliably acts on -- the call has to be named."""
    text = cycle.message("contextual-policies", cycle.plan(_rows()), "tok")
    assert 'read_artifact(kind="draft", slug="contextual-policies")' in text
    assert "FIRST" in text
    assert "stale" in text


def test_the_approved_route_also_rereads():
    """Social copy derives from the draft, so a stale copy poisons that too."""
    text = cycle.message("contextual-policies",
                         cycle.plan(_rows("APPROVED")), "tok")
    assert 'read_artifact(kind="draft"' in text


def test_a_human_edit_forbids_blog_writer_rewriting_it():
    """The destructive path: step 7 would hand the draft to blog_writer, which
    rewrites what it is given."""
    edit = cycle.HumanEdit("contextual-policies", reason="", changed=True)
    text = cycle.message("contextual-policies", cycle.plan(_rows()), "tok",
                         human_edit=edit)
    assert "do NOT send the feedback to `blog_writer`" in text
    assert "do NOT re-stage the draft" in text
    assert "Only a PASS continues to gate 1." in text


def test_the_editor_still_judges_a_human_edited_draft():
    """The chosen semantics: reviewed, but not overwritten."""
    edit = cycle.HumanEdit("contextual-policies", changed=True)
    text = cycle.message("contextual-policies", cycle.plan(_rows()), "tok",
                         human_edit=edit)
    assert "step 6" in text and "editor" in text


def test_the_reason_is_quoted_verbatim():
    reason = "The lede buries the point; I rewrote it myself."
    edit = cycle.HumanEdit("contextual-policies", reason=reason, changed=True)
    text = cycle.message("contextual-policies", cycle.plan(_rows()), "tok",
                         human_edit=edit)
    assert f"> {reason}" in text
    assert "reviewer feedback" in text


def test_no_reason_means_no_empty_quote_block():
    edit = cycle.HumanEdit("contextual-policies", reason="", changed=True)
    text = cycle.message("contextual-policies", cycle.plan(_rows()), "tok",
                         human_edit=edit)
    # Not "verbatim": the no-overwrite clause uses that word for the editor's
    # feedback whether or not a reason was given. Check the quote block itself.
    assert "stated reason" not in text
    assert "\n> " not in text


def test_an_unchanged_draft_is_flagged_in_the_instruction():
    edit = cycle.HumanEdit("contextual-policies", changed=False)
    text = cycle.message("contextual-policies", cycle.plan(_rows()), "tok",
                         human_edit=edit)
    assert "does not appear to have changed" in text


def test_an_undetermined_change_makes_no_claim():
    edit = cycle.HumanEdit("contextual-policies", changed=None)
    text = cycle.message("contextual-policies", cycle.plan(_rows()), "tok",
                         human_edit=edit)
    assert "does not appear to have changed" not in text


def test_an_edit_for_another_slug_is_ignored():
    """A receipt must never leak its no-overwrite clause onto a different slug."""
    edit = cycle.HumanEdit("some-other-slug", reason="not about this one")
    text = cycle.message("contextual-policies", cycle.plan(_rows()), "tok",
                         human_edit=edit)
    assert "blog_writer" not in text
    assert "not about this one" not in text


def test_run_all_ignores_a_human_edit():
    """One slug's hand-edit must not silence blog_writer for a whole batch."""
    rows = _rows() + [{"slug": "other", "status": "DRAFTED",
                       "has_draft": True, "has_social": False}]
    edit = cycle.HumanEdit("contextual-policies", reason="mine", changed=True)
    text = cycle.message(cycle.RUN_ALL, cycle.plan(rows), "tok", human_edit=edit)
    assert "do NOT send the feedback to `blog_writer`" not in text
    assert "mine" not in text


# -- the prompt itself -----------------------------------------------------


def test_config_step_six_mandates_the_reread():
    """The console is not the only entry point: the 09:00 scheduled session and
    the terminal REPL use the prompt directly, so the rule belongs there too."""
    text = (EXAMPLE_ROOT / "config.yaml").read_text(encoding="utf-8")
    step6 = text.split("6. ", 1)[1].split("7. ", 1)[0]
    assert 'read_artifact(kind="draft"' in step6
    assert "FIRST" in step6
    assert "stale" in step6


def test_config_step_seven_protects_a_human_edited_draft():
    text = (EXAMPLE_ROOT / "config.yaml").read_text(encoding="utf-8")
    step7 = text.split("7. On REVISE", 1)[1].split("8. ", 1)[0]
    assert "EXCEPTION" in step7
    assert "human-edited" in step7
    assert "do NOT send it to" in step7 and "blog_writer" in step7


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


# -- gate-aware clearing ---------------------------------------------------
#
# Receipts are keyed by slug alone, and one slug now has two gates that can be
# declined with a reason: gate 0 on the outline and gate 2b on the social copy.
# Clearing without checking the gate dropped the wrong one, taking the human's
# earlier reason with it.


def test_clearing_checks_the_gate_when_one_is_named():
    with tempfile.TemporaryDirectory() as tmp:
        cfg = _Cfg(Path(tmp))
        state.record_decline(cfg, "a", cycle.OUTLINE_GATE, "wrong angle")

        # A gate-2b handler must not clear a gate-0 receipt.
        state.clear_decline(cfg, "a", cycle.SOCIAL_GATE)
        assert state.declined_gates(cfg)["a"]["reason"] == "wrong angle", (
            "a mismatched gate must leave the receipt alone")

        state.clear_decline(cfg, "a", cycle.OUTLINE_GATE)
        assert state.declined_gates(cfg) == {}, "the matching gate clears it"


def test_clearing_without_a_gate_stays_unconditional():
    """Dismissal and resume pass no gate and must still clear."""
    with tempfile.TemporaryDirectory() as tmp:
        cfg = _Cfg(Path(tmp))
        state.record_decline(cfg, "a", cycle.OUTLINE_GATE, "")
        state.clear_decline(cfg, "a")
        assert state.declined_gates(cfg) == {}
