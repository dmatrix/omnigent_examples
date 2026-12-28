"""Executable spec for ``console/cycle.py`` -- what to run, and from where.

The Run control used to be one button meaning "pull the next READY entry and
run the whole workflow". That is step 1 of the supervisor's prompt, and once the
backlog has no READY entries -- its normal state after a few cycles -- the
button could do nothing at all while four DRAFTED entries sat waiting for an
editor verdict. The live backlog was in exactly that state: zero READY, five
resumable.

So the control picks a target, and a target carries a resume point. The
invariants worth pinning:

* **PUBLISHED is excluded, everything else is offered.** Including a status this
  console does not recognise -- hiding an entry is worse than offering it with
  a "re-read from disk" instruction.
* **Disk beats the backlog.** A DRAFTED entry with no draft file restarts at
  step 2 rather than being sent to an editor with nothing to read.
* **APPROVED resumes at step 8, not step 9.** ``publish_gate``'s
  ``_publish_gate_approved_slugs`` record is session state and is not exposed
  over the API, so a new session has no memory of the earlier gate-1 approval
  and R6/R7 would DENY the social step. Re-running the idempotent gate-1 write
  restores it. This is the counter-intuitive one, so it is tested hardest.
* **A stale selection never runs the wrong slug.**

Run it either way::

    python examples/content_factory/tests/test_console_cycle.py
    pytest examples/content_factory/tests/

Stdlib only; pure functions over plain dicts.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

EXAMPLE_ROOT = Path(__file__).resolve().parent.parent


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cycle = _load(EXAMPLE_ROOT / "console" / "cycle.py", "cycle_under_test")


def _row(slug, status, *, draft=True, social=False, outline=True):
    return {"slug": slug, "status": status, "has_draft": draft,
            "has_social": social, "has_outline": outline}


#: The live backlog at the time this was written: no READY, five resumable.
REAL = [
    _row("build-content-factories", "PUBLISHED", social=True),
    _row("mlflow-auto-issue-detection", "PUBLISHED", social=True),
    _row("contextual-policies", "DRAFTED"),
    _row("cross-harness-delegation", "DRAFTED"),
    _row("stateful-risk-scoring", "APPROVED", social=True),
    _row("guarded-tools-escalation", "DRAFTED"),
    _row("recurring-schedules", "DRAFTED"),
]


def _by_slug(targets):
    return {t.slug: t for t in targets}


# -- what gets offered -----------------------------------------------------


def test_published_entries_are_not_offered():
    slugs = {t.slug for t in cycle.plan(REAL)}
    assert "build-content-factories" not in slugs
    assert "mlflow-auto-issue-detection" not in slugs
    assert len(slugs) == 5


def test_the_old_button_would_have_had_nothing_to_do():
    """The regression that motivated this: zero READY, five runnable."""
    assert not [r for r in REAL if r["status"] == "READY"]
    assert len(cycle.plan(REAL)) == 5


def test_backlog_order_is_preserved():
    """File order is the order a human maintains the backlog in."""
    assert [t.slug for t in cycle.plan(REAL)] == [
        "contextual-policies", "cross-harness-delegation", "stateful-risk-scoring",
        "guarded-tools-escalation", "recurring-schedules",
    ]


def test_rows_without_a_slug_are_skipped():
    assert cycle.plan([{"slug": "", "status": "READY"}]) == []


# -- resume points ---------------------------------------------------------


def test_ready_starts_from_the_outline():
    (target,) = cycle.plan([_row("x", "READY", draft=False)])
    assert target.step == 2


def test_drafted_resumes_at_the_editor():
    (target,) = cycle.plan([_row("x", "DRAFTED")])
    assert target.step == 6
    assert "editor" in target.where


def test_edited_is_treated_as_drafted():
    """``EDITED`` is legal but unused; it must not fall through to a default."""
    (target,) = cycle.plan([_row("x", "EDITED")])
    assert target.step == 6


def test_disk_beats_the_backlog_when_the_draft_is_missing():
    """Sending an editor a draft that is not there wastes a sub-agent turn."""
    (target,) = cycle.plan([_row("x", "DRAFTED", draft=False)])
    assert target.step == 2
    assert "missing" in target.where


def test_approved_resumes_at_gate_one_not_gate_two():
    """The counter-intuitive one. Gate 1 is re-run to restore a session record
    that lives nowhere on disk; resuming at step 9 would be DENIED by R6/R7."""
    (target,) = cycle.plan([_row("x", "APPROVED", social=True)])
    assert target.step == 8, "step 9 would hit R6/R7 DENY in a fresh session"
    assert "session state" in target.why
    assert "idempotent" in target.why


def test_approved_mentions_already_staged_social():
    """Already-staged copy is the trap that caused the skip: the supervisor saw
    the files, called the step done, and jumped from gate 1 to the cycle log.
    The instruction has to say that files are not an approval."""
    staged = cycle.plan([_row("x", "APPROVED", social=True)])[0]
    bare = cycle.plan([_row("x", "APPROVED", social=False)])[0]
    assert "ALREADY staged" in staged.why
    assert "not an approval" in staged.why
    assert "ALREADY staged" not in bare.why


def test_approved_always_demands_the_social_gate():
    """Whether or not gate 1 needs re-running, gate 2b is mandatory."""
    for done in (frozenset(), {"x"}):
        target = cycle.plan([_row("x", "APPROVED", social=True)], done)[0]
        assert "request_social_approval" in target.why
        assert "MANDATORY" in target.why
        assert "Do NOT skip to the cycle log" in target.why


def test_gate1_already_approved_skips_the_reapproval():
    """The complaint: a third gate-1 card for a draft approved twice already."""
    plain = cycle.plan([_row("x", "APPROVED")])[0]
    assert plain.step == 8, "without the record, gate 1 must be re-established"
    known = cycle.plan([_row("x", "APPROVED")], {"x"})[0]
    assert known.step == 9
    assert "Do NOT write APPROVED again" in known.why
    assert "do NOT re-raise gate 1" in known.why


def test_gate1_memory_does_not_leak_between_slugs():
    targets = {t.slug: t for t in cycle.plan(
        [_row("a", "APPROVED"), _row("b", "APPROVED")], {"a"})}
    assert targets["a"].step == 9
    assert targets["b"].step == 8


def test_unknown_status_is_offered_not_hidden():
    (target,) = cycle.plan([_row("x", "ARCHIVED")])
    assert target.step == 2
    assert "does not recognise" in target.why


# -- the menu --------------------------------------------------------------


def test_every_label_maps_back_to_its_own_slug():
    targets = cycle.plan(REAL)
    choices = cycle.choices(targets)
    for target in targets:
        assert choices[target.label] == target.slug


def test_labels_show_status_and_resume_step():
    target = _by_slug(cycle.plan(REAL))["stateful-risk-scoring"]
    assert "APPROVED" in target.label and "step 8" in target.label


def test_run_all_is_offered_only_when_it_means_something():
    many = cycle.choices(cycle.plan(REAL))
    assert cycle.RUN_ALL in many.values()
    one = cycle.choices(cycle.plan([_row("x", "DRAFTED")]))
    assert cycle.RUN_ALL not in one.values(), "Run all of one is just that one"
    assert cycle.choices([]) == {}


def test_run_all_sorts_last():
    labels = list(cycle.choices(cycle.plan(REAL)))
    assert labels[-1].startswith("Run all")
    assert labels[0].startswith("contextual-policies"), "default is the first entry"


# -- the message -----------------------------------------------------------


def test_single_message_names_the_slug_and_pins_the_step():
    targets = cycle.plan(REAL)
    text = cycle.message("contextual-policies", targets, "tok-1")
    assert "`contextual-policies`" in text
    assert "step 6" in text
    assert "[cycle-token: tok-1]" in text
    # The whole point: it must not be allowed to choose for itself.
    assert "Do not call `read_backlog` to choose a different entry" in text
    assert "any other slug" in text


def test_single_message_does_not_mention_other_slugs():
    targets = cycle.plan(REAL)
    text = cycle.message("contextual-policies", targets, "tok")
    for other in ("cross-harness-delegation", "guarded-tools-escalation",
                  "recurring-schedules", "stateful-risk-scoring"):
        assert other not in text


def test_run_all_lists_every_target_with_its_own_step():
    targets = cycle.plan(REAL)
    text = cycle.message(cycle.RUN_ALL, targets, "tok")
    for target in targets:
        assert f"`{target.slug}`" in text
        assert f"step {target.step}" in text
    assert "Finish each one completely" in text


def test_run_all_warns_when_the_ceiling_will_bite():
    targets = cycle.plan(REAL)
    assert len(targets) == 5
    tight = cycle.message(cycle.RUN_ALL, targets, "tok", ceiling=3)
    assert "at most 3 distinct articles" in tight
    assert "last 2 will be denied" in tight
    roomy = cycle.message(cycle.RUN_ALL, targets, "tok", ceiling=5)
    assert "denied" not in roomy, "no warning when the ceiling is not reached"
    silent = cycle.message(cycle.RUN_ALL, targets, "tok", ceiling=None)
    assert "distinct articles" not in silent


def test_run_all_on_an_empty_plan_says_so_rather_than_inventing_work():
    text = cycle.message(cycle.RUN_ALL, [], "tok")
    assert "every backlog entry is PUBLISHED" in text
    assert "[cycle-token: tok]" in text


def test_a_stale_selection_raises_instead_of_running_the_wrong_slug():
    """If the backlog changed under the menu, refuse -- never substitute."""
    targets = cycle.plan(REAL)
    try:
        cycle.message("a-slug-that-was-published-meanwhile", targets, "tok")
    except ValueError as exc:
        assert "not in the current plan" in str(exc)
    else:
        raise AssertionError("a stale selection must not silently pick a target")


def test_every_message_carries_the_token():
    targets = cycle.plan(REAL)
    for target in [t.slug for t in targets] + [cycle.RUN_ALL]:
        assert "[cycle-token: tok]" in cycle.message(target, targets, "tok")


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


# ══ gate 0: the outline review ═════════════════════════════════════════════
#
# The cheap rejection point. Before it existed the first human decision in a
# cycle was gate 1, after a draft and an editor loop had already been paid for,
# so a wrong *angle* cost the same as a wrong sentence.


def test_ready_resumes_at_the_outline_not_the_draft():
    """Step 2 now means "ask blog_writer for an outline", not "write one"."""
    target = cycle.plan([_row("alpha", "READY", draft=False, outline=False)])[0]
    assert target.step == 2
    assert "gate 0" in target.where
    assert "request_outline_approval" in target.why
    assert "Do not draft" in target.why


def test_outlined_re_runs_gate_0_when_this_session_did_not_approve_it():
    """Same session-state problem APPROVED has, so the same re-approve shape.

    ``publish_gate`` keeps the approved-outline record in session state, so a
    later session holds no proof of it and R11 denies the draft staging.
    """
    target = cycle.plan([_row("alpha", "OUTLINED", draft=False)])[0]
    assert target.step == 2
    assert "re-approve outline" in target.where
    assert "request_outline_approval" in target.why
    assert "R11" in target.why


def test_outlined_goes_straight_to_drafting_when_gate_0_was_just_approved():
    """Re-asking would raise a card for an angle signed off minutes ago."""
    target = cycle.plan(
        [_row("alpha", "OUTLINED", draft=False)],
        frozenset(), frozenset({"alpha"}),
    )[0]
    assert target.step == 3
    assert "Do NOT re-raise gate 0" in target.why


def test_outlined_with_no_outline_on_disk_restages_it():
    """Disk beats the backlog here too, exactly as it does for DRAFTED."""
    target = cycle.plan([_row("alpha", "OUTLINED", draft=False, outline=False)])[0]
    assert target.step == 2
    assert "outline missing" in target.where


def test_gate0_scanner_reads_only_a_completed_approval():
    """A parked call is not an approval; a failed one records nothing."""
    call = {"type": "function_call", "name": "request_outline_approval",
            "call_id": "c1", "arguments": '{"slug": "alpha"}'}
    done = {"type": "function_call_output", "call_id": "c1",
            "output": '{"slug": "alpha", "outline": "## x"}'}
    assert cycle.gate0_approved_from_items([call, done]) == frozenset({"alpha"})
    assert cycle.gate0_approved_from_items([call]) == frozenset()


def test_outline_revision_routes_to_the_writer_not_the_social_writer():
    """Each gate's reason goes to the agent that owns the artifact.

    Sending gate 0's reason to ``social_writer`` would have it rewrite copy
    that does not exist yet.
    """
    message = cycle.outline_revision_message("alpha", "the angle is wrong")
    assert "the angle is wrong" in message
    assert "blog_writer" in message
    assert "social_writer" not in message
    assert "Do not draft anything" in message


def test_a_human_edited_outline_is_not_sent_back_to_the_writer():
    """``blog_writer`` rewrites what it is given, which would destroy them."""
    message = cycle.outline_revision_message("alpha", "fixed it myself", edited=True)
    assert "Do NOT send this to `blog_writer`" in message
    assert "read_artifact" in message
