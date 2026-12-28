"""The dashboard panel's data, read straight off disk.

This is the one panel that needs no Omnigent server at all, which is why the
console is useful at cold start: backlog state, artifact coverage and the
all-time published count are all on disk. Only gates and run progress need the
API.

Everything here goes through ``content_store`` so the console and the factory's
own tools cannot disagree about what is on disk.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

STATUS_ORDER = ("READY", "OUTLINED", "DRAFTED", "EDITED", "APPROVED", "PUBLISHED")

#: Present/absent marks. Unicode rather than text so the table reads at a
#: glance, matching docs/mockups/content_factory_console.png.
TICK = "✓"
DASH = "—"

#: Column order for the rendered table, matching the mockup. ``title`` is
#: carried in the row data but not displayed -- it is long enough to squeeze
#: every other column, and the slug already identifies the entry.
DISPLAY_COLUMNS = (
    "slug", "status", "outline", "draft", "social", "published", "posted", "shipped today",
)

#: Status pill colours, from the mockup's palette. Keyed on the exact statuses
#: ``content_store.VALID_STATUSES`` allows, so a new status degrades to no
#: colour rather than to a misleading one.
STATUS_STYLE = {
    "PUBLISHED": "background-color: rgba(33,195,84,0.16); color: #0B6B2B; font-weight: 600",
    "APPROVED": "background-color: rgba(41,128,185,0.16); color: #1A5276; font-weight: 600",
    "DRAFTED": "background-color: rgba(255,189,69,0.20); color: #926C05; font-weight: 600",
    "EDITED": "background-color: rgba(255,189,69,0.20); color: #926C05; font-weight: 600",
    "OUTLINED": "background-color: rgba(142,97,206,0.18); color: #5B3A8E; font-weight: 600",
    "READY": "background-color: #F0F2F6; color: rgba(49,51,63,0.60); font-weight: 600",
}

_PRESENT = "color: #21C354; font-weight: 700"
_ABSENT = "color: rgba(49,51,63,0.25)"
_SLUG = "font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.86em"


@dataclass
class Totals:
    """The figures above the table.

    ``shipped_today`` and ``ceiling`` are deliberately separate numbers, never a
    fraction. They used to come from different worlds -- the count from disk and
    the ceiling from a policy argument whose live counter no REST route exposed
    -- so "3/5" would have implied knowledge the console did not have.

    The console now OWNS the ceiling (``FACTORY_MAX_ARTICLES_PER_DAY``) and
    counts against it from the same disk receipts, so a fraction would finally
    be truthful. They stay separate anyway: the scheduler's admission check is
    the thing that enforces it, and a metric that looks like a progress bar
    invites reading it as one.
    """

    published_all_time: int = 0
    shipped_today: int = 0
    ceiling: int | None = None
    ready: int = 0
    utc_date: str = ""


def _channels(values: list) -> str:
    """Render channel lists as ``x . in``, as the mockup does.

    ``linkedin`` is abbreviated because the full word is wider than the whole
    rest of the column and forces the table to scroll.
    """
    if not values:
        return DASH
    short = {"linkedin": "in"}
    return " · ".join(short.get(v, v) for v in values)


def _coverage(artifacts: dict) -> dict[str, str]:
    """Compact per-row artifact marks for the table."""
    published_files = artifacts.get("published_files") or []
    return {
        "outline": TICK if artifacts.get("outline") else DASH,
        "draft": TICK if artifacts.get("draft") else DASH,
        "social": _channels(artifacts.get("social_variants") or []),
        "published": f"{len(published_files)} files" if published_files else DASH,
        "posted": _channels(artifacts.get("posted_channels") or []),
    }


def build(content_store: Any, root: Path, ceiling: int | None = None
          ) -> tuple[list[dict], Totals]:
    """Rows for the table, plus the totals above it.

    :param content_store: The ``content_store`` module, injected so this stays
        importable without the factory bundle on ``sys.path``.
    :param root: Content root.
    :returns: ``(rows, totals)``. Rows are in backlog file order, which is the
        order a human maintains the backlog in -- not sorted by status, so the
        table does not reshuffle itself as a cycle advances.
    """
    snapshot = content_store.dashboard_snapshot(root)
    shipped = content_store.shipped_today(root)

    rows = []
    ready = 0
    for entry in snapshot.get("entries", []):
        status = entry.get("status", "")
        if status == "READY":
            ready += 1
        slug = entry.get("slug", "")
        artifacts = entry.get("artifacts") or {}
        marks = _coverage(artifacts)
        receipt = shipped.get(slug) or {}
        rows.append(
            {
                "slug": slug,
                "status": status,
                "title": entry.get("title", ""),
                **marks,
                "shipped today": TICK if receipt else DASH,
                # Carried, not displayed -- like ``title``. ``styled_table``
                # projects onto DISPLAY_COLUMNS, so these never reach the table.
                # ``cycle.plan`` needs the raw booleans rather than the ✓/—
                # marks to work out where a slug can resume.
                "has_outline": bool(artifacts.get("outline")),
                "has_draft": bool(artifacts.get("draft")),
                "has_social": bool(artifacts.get("social_variants")),
            }
        )

    totals = Totals(
        published_all_time=int(snapshot.get("published_article_count") or 0),
        shipped_today=len(shipped),
        ceiling=ceiling,
        ready=ready,
        utc_date=str(snapshot.get("utc_date") or ""),
    )
    return rows, totals


#: Statuses hidden unless you ask for them. ``PUBLISHED`` is finished work: it
#: is history, not a working set, and it accumulates forever. Leaving it in by
#: default also made the table disagree with the Run menu, which excludes it --
#: the table offered 7 rows while only 4 were runnable, inviting "why can't I
#: run that one?".
HIDDEN_BY_DEFAULT = ("PUBLISHED",)


def statuses_present(rows: list[dict]) -> list[str]:
    """Statuses actually in the backlog, in pipeline order.

    Pipeline order first, then anything unrecognised, so a status this console
    does not know about still appears in the picker instead of being silently
    unselectable.
    """
    found = {str(row.get("status") or "") for row in rows} - {""}
    ordered = [status for status in STATUS_ORDER if status in found]
    ordered += sorted(found - set(STATUS_ORDER))
    return ordered


def default_statuses(rows: list[dict]) -> list[str]:
    """The picker's initial selection: everything that is not finished."""
    return [s for s in statuses_present(rows) if s not in HIDDEN_BY_DEFAULT]


def filter_rows(rows: list[dict], statuses) -> list[dict]:
    """Rows whose status is in ``statuses``, in their original order.

    An empty selection yields no rows, deliberately. Falling back to "show
    everything" would make deselecting the last status look like a bug.
    """
    allowed = set(statuses or ())
    return [row for row in rows if str(row.get("status") or "") in allowed]


def hidden_note(rows: list[dict], shown: list[dict]) -> str:
    """One line stating what the table is not showing.

    A table that quietly drops rows is a lie of omission, and this console is
    careful about that elsewhere -- the ceiling metric refuses to imply policy
    state, and the gates panel shows no count rather than a misleading zero.
    """
    total, visible = len(rows), len(shown)
    if total == visible:
        return f"{total} entr{'y' if total == 1 else 'ies'}"
    hidden = total - visible
    # Name the statuses being withheld rather than just the number, so the
    # line is actionable without opening the picker.
    missing = [s for s in statuses_present(rows)
               if s not in {str(r.get("status") or "") for r in shown}]
    detail = f" ({', '.join(s.lower() for s in missing)})" if missing else ""
    return f"{visible} of {total} shown / {hidden} hidden{detail}"


def styled_table(rows: list[dict]):
    """A pandas Styler for the dashboard table, coloured as in the mockup.

    A Styler rather than hand-written HTML so the table keeps ``st.dataframe``'s
    sorting and column resizing; an HTML table would look identical and lose
    both. pandas is imported here rather than at module scope to keep this
    module cheap to import for the headless smoke script.

    :returns: A Styler, or the plain row list when there is nothing to style.
    """
    import pandas as pd

    if not rows:
        return rows

    frame = pd.DataFrame(rows)
    columns = [c for c in DISPLAY_COLUMNS if c in frame.columns]
    frame = frame[columns]

    mark_columns = [
        c for c in ("outline", "draft", "social", "published", "posted", "shipped today")
        if c in frame.columns
    ]

    def mark_style(value: Any) -> str:
        return _ABSENT if value in ("", DASH, None) else _PRESENT

    styler = frame.style
    if "status" in frame.columns:
        styler = styler.map(lambda v: STATUS_STYLE.get(str(v), ""), subset=["status"])
    if mark_columns:
        styler = styler.map(mark_style, subset=mark_columns)
    if "slug" in frame.columns:
        styler = styler.map(lambda _v: _SLUG, subset=["slug"])
    return styler


def bundle_is_newer_than(content_store: Any, root: Path, since_epoch: float) -> list[str]:
    """Which agent-definition files changed since the server started.

    ``_preregister_agent`` runs only at server startup, so editing
    ``config.yaml``, a prompt, a policy or a sub-agent config has no effect
    until the backend is restarted. Surfacing that is cheaper than letting
    someone debug a change that was never loaded.

    Tool files are excluded on purpose: the runner spawns a fresh subprocess per
    tool call, so those are picked up without a restart.
    """
    watched: list[Path] = [root / "config.yaml"]
    watched.extend(sorted((root / "policies").glob("*.py")))
    watched.extend(sorted((root / "agents").glob("*/config.yaml")))
    watched.extend(sorted((root / "skills").glob("*/SKILL.md")))

    changed = []
    for path in watched:
        try:
            if path.stat().st_mtime > since_epoch:
                changed.append(str(path.relative_to(root)))
        except OSError:
            continue
    return changed
