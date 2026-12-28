"""Executable spec for the dashboard's status filter.

The table listed every backlog entry, including finished ones. Two problems:
``PUBLISHED`` accumulates forever and pushes the actionable rows down, and the
table disagreed with the Run menu, which excludes ``PUBLISHED`` via
``cycle.TERMINAL`` -- 7 rows listed, 4 runnable, inviting "why can't I run that
one?".

So the table defaults to unfinished work. The rules that keep that honest:

* **It says what it is hiding.** A table that quietly drops rows is a lie of
  omission, and this console refuses that elsewhere -- the ceiling metric will
  not imply policy state, and the gates panel shows no count rather than a
  misleading zero.
* **An unrecognised status is still offered.** ``EDITED`` is legal-but-unused
  today; a published-on/off checkbox would have made it vanish without trace.
* **An empty selection shows nothing**, rather than falling back to "show
  everything", which would make deselecting the last status look like a bug.

The metrics and the belt are deliberately NOT filtered; that is asserted in
``test_belt.py`` by construction, since they are built from the unfiltered rows.

Run it either way::

    python examples/content_factory/tests/test_console_dashboard_filter.py
    pytest examples/content_factory/tests/

Stdlib only.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

EXAMPLE_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = EXAMPLE_ROOT / "console"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


dash = _load(CONSOLE / "dashboard.py", "dash_filter_test")
cycle = _load(CONSOLE / "cycle.py", "cycle_filter_test")


def _row(slug, status):
    return {"slug": slug, "status": status, "has_draft": True, "has_social": False}


#: The live backlog's shape when this was written.
ROWS = [
    _row("build-content-factories", "PUBLISHED"),
    _row("mlflow-auto-issue-detection", "PUBLISHED"),
    _row("contextual-policies", "PUBLISHED"),
    _row("cross-harness-delegation", "DRAFTED"),
    _row("stateful-risk-scoring", "APPROVED"),
    _row("guarded-tools-escalation", "DRAFTED"),
    _row("recurring-schedules", "DRAFTED"),
]


# -- what the picker offers ------------------------------------------------


def test_statuses_are_listed_in_pipeline_order():
    assert dash.statuses_present(ROWS) == ["DRAFTED", "APPROVED", "PUBLISHED"]


def test_an_unrecognised_status_is_still_offered():
    """A checkbox would have swallowed it; the picker must not."""
    rows = ROWS + [_row("odd-one", "ARCHIVED")]
    present = dash.statuses_present(rows)
    assert "ARCHIVED" in present
    assert present[-1] == "ARCHIVED", "unknown statuses sort after the pipeline"


def test_edited_would_appear_if_it_were_ever_used():
    rows = [_row("a", "EDITED"), _row("b", "DRAFTED")]
    assert dash.statuses_present(rows) == ["DRAFTED", "EDITED"]


def test_empty_backlog_offers_nothing():
    assert dash.statuses_present([]) == []
    assert dash.default_statuses([]) == []


def test_blank_statuses_are_not_offered():
    assert dash.statuses_present([{"slug": "x", "status": ""}]) == []


# -- the default selection -------------------------------------------------


def test_published_is_hidden_by_default():
    assert dash.default_statuses(ROWS) == ["DRAFTED", "APPROVED"]
    assert "PUBLISHED" in dash.HIDDEN_BY_DEFAULT


def test_the_default_matches_what_the_run_menu_offers():
    """The disagreement that motivated this: the table listed rows the Run
    menu would never accept."""
    shown = dash.filter_rows(ROWS, dash.default_statuses(ROWS))
    assert {r["slug"] for r in shown} == {t.slug for t in cycle.plan(ROWS)}


def test_an_all_published_backlog_defaults_to_an_empty_table():
    """Correct, and the caption explains it rather than looking broken."""
    rows = [_row("a", "PUBLISHED"), _row("b", "PUBLISHED")]
    assert dash.default_statuses(rows) == []
    assert dash.filter_rows(rows, dash.default_statuses(rows)) == []


# -- filtering -------------------------------------------------------------


def test_filtering_preserves_backlog_order():
    shown = dash.filter_rows(ROWS, ["DRAFTED", "APPROVED"])
    assert [r["slug"] for r in shown] == [
        "cross-harness-delegation", "stateful-risk-scoring",
        "guarded-tools-escalation", "recurring-schedules"]


def test_selecting_one_status_narrows_to_it():
    shown = dash.filter_rows(ROWS, ["APPROVED"])
    assert [r["slug"] for r in shown] == ["stateful-risk-scoring"]


def test_an_empty_selection_shows_nothing():
    """Not "show everything" -- that would make deselecting look like a bug."""
    assert dash.filter_rows(ROWS, []) == []
    assert dash.filter_rows(ROWS, None) == []


def test_selecting_everything_shows_everything():
    shown = dash.filter_rows(ROWS, dash.statuses_present(ROWS))
    assert len(shown) == len(ROWS)


# -- the honesty line ------------------------------------------------------


def test_the_note_states_the_count_and_the_withheld_status():
    shown = dash.filter_rows(ROWS, dash.default_statuses(ROWS))
    note = dash.hidden_note(ROWS, shown)
    assert "4 of 7 shown" in note
    assert "3 hidden" in note
    assert "published" in note, "name what is withheld, not just how many"


def test_the_note_claims_nothing_when_nothing_is_hidden():
    note = dash.hidden_note(ROWS, ROWS)
    assert "hidden" not in note
    assert "7 entries" in note


def test_the_note_is_singular_for_one_entry():
    one = [_row("a", "DRAFTED")]
    assert dash.hidden_note(one, one) == "1 entry"


def test_the_note_covers_a_fully_empty_table():
    note = dash.hidden_note(ROWS, [])
    assert "0 of 7 shown" in note and "7 hidden" in note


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
