"""Update one content-factory backlog entry's status in place."""

from __future__ import annotations

import re

from omnigent_client.tools import tool

# ``content_store`` holds the one copy of the factory's path and parsing rules.
# It lives at the bundle root, not in this directory, because every ``.py`` here
# is imported as a tool at agent load time. The tool subprocess imports this
# file via ``spec_from_file_location`` with ``sys.path[0]`` set to
# ``omnigent/tools/``, so neither a sibling nor a relative import resolves:
# prefer the dotted path the policy also uses (needs ``PYTHONPATH=<repo root>``,
# which the console launcher exports), and fall back to putting the bundle root
# on ``sys.path``. The fallback only affects *import* resolution -- the content
# root itself still comes from ``CONTENT_FACTORY_ROOT`` or the cwd, never from
# ``__file__``, which in a runner points into a frozen agent-cache copy.
try:
    from examples.content_factory import content_store as cs
except ImportError:  # pragma: no cover - depends on how the runner was started
    import sys as _sys
    from pathlib import Path as _Path

    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))
    import content_store as cs


# The whole lifecycle, in order: READY is the first state an entry can be in.
# There is deliberately no pre-READY parking state — an entry you do not want
# written yet simply is not READY, and anything that is not READY is skipped
# because read_backlog filters on an exact status match.
#
# OUTLINED sits between READY and DRAFTED and means "a human approved the angle".
# It exists because drafting is the expensive step: the outline gate (publish_gate
# R10) is the cheap place to reject a wrong angle, and the status is what lets a
# cycle resume at drafting in a LATER session, after the gate's own session-state
# record is gone. Writing it is ungated -- the human signature is recorded by the
# gate on `request_outline_approval`, not by this write.
#
# Keeping this tuple closed is the point. A near-miss like "DRAFT" is one
# character from "DRAFTED" and would mean the opposite thing, so it is
# rejected rather than quietly written.
#
# Deliberately a literal rather than an alias of
# ``content_store.VALID_STATUSES``: tests/test_publish_gate.py reads it out of
# this source with ``ast.literal_eval``, without importing the module, so the
# gate-coverage invariant holds in a checkout with no Omnigent installed.
# tests/test_content_store.py asserts the two agree, so the duplication cannot
# drift.
VALID_STATUSES = ("READY", "OUTLINED", "DRAFTED", "EDITED", "APPROVED", "PUBLISHED")


@tool
def update_backlog(slug: str, status: str) -> dict:
    """Update a backlog entry's status without reformatting other entries.

    :param slug: Slug of the entry to update.
    :param status: New status, one of READY through PUBLISHED.
    :returns: The old and new status, or a clear error dict.
    """
    if status not in VALID_STATUSES:
        return {"error": f"Unknown status: {status}. Valid statuses: {', '.join(VALID_STATUSES)}"}

    path = cs.backlog_path(cs.content_root())
    try:
        with open(path, encoding="utf-8", newline="") as backlog_file:
            content = backlog_file.read()
    except OSError as error:
        return {"error": f"Unable to read backlog: {error}"}

    pattern = re.compile(
        rf"(?ms)(^## {re.escape(slug)}\r?\n(?:(?!^## ).)*?^- status: )([^\r\n]+)(?=\r?\n|\Z)"
    )
    match = pattern.search(content)
    if match is None:
        if re.search(rf"(?m)^## {re.escape(slug)}\r?$", content):
            return {"error": f"Backlog entry has no status: {slug}"}
        return {"error": f"Unknown backlog slug: {slug}"}

    old_status = match.group(2)
    updated_content = content[: match.start(2)] + status + content[match.end(2) :]
    try:
        with open(path, "w", encoding="utf-8", newline="") as backlog_file:
            backlog_file.write(updated_content)
    except OSError as error:
        return {"error": f"Unable to update backlog: {error}"}

    return {"slug": slug, "old_status": old_status, "new_status": status}
