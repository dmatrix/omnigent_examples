"""Stage a content-factory artifact in the local artifacts directory."""

from __future__ import annotations

import os
from datetime import datetime, timezone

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


# Separator written before an appended cycle entry, so a day with several
# cycles reads as a sequence instead of one undifferentiated blob.
_CYCLE_ENTRY_SEPARATOR = "\n---\n\n*Cycle entry: `{slug}` — {timestamp}*\n\n"


def _cycle_entry_separator(path, slug: str) -> str:
    """Build the break that precedes an appended cycle entry.

    Prepends a newline only when the existing log does not already end with
    one, so the rule renders as a rule rather than drifting into the previous
    entry's last paragraph.
    """
    with open(path, "rb") as existing:
        existing.seek(-1, os.SEEK_END)
        ends_with_newline = existing.read(1) == b"\n"
    separator = _CYCLE_ENTRY_SEPARATOR.format(
        slug=slug,
        timestamp=f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}",
    )
    return separator if ends_with_newline else "\n" + separator


@tool
def save_artifact(kind: str, slug: str, content: str, variant: str = "") -> dict:
    """Save a staged artifact locally.

    Resolves through ``content_store.artifact_path`` -- the same table
    ``read_artifact`` reads through, so a write and its matching read cannot
    land in different places.

    :param kind: Artifact kind: cycle, outline, draft, social, or dashboard.
    :param slug: Backlog slug associated with the artifact.
    :param content: Markdown content to save.
    :param variant: Social variant: x or linkedin.
    :returns: A dict of ``path``, ``bytes`` and ``kind``. ``bytes`` is the size
        of the file at ``path`` AFTER this call, not the size of ``content``.
        The two differ only for ``kind="cycle"``, which appends: a day's
        cycle log accumulates one entry per cycle, so its reported size grows
        with each call. For ``outline``, ``draft`` and ``social`` the file is
        truncated and rewritten, so the resulting size equals the content size
        as before. ``dashboard`` also overwrites because it is a current-state
        snapshot at ``artifacts/dashboard.md``.
    """
    path = cs.artifact_path(cs.content_root(), kind, slug, variant)
    if path is None:
        return {
            "error": "kind must be cycle, outline, draft, dashboard, or social with variant x or linkedin"
        }

    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "cycle":
        # Cycle logs are keyed by UTC date, and a day can run more than one
        # cycle. Truncating here destroyed every earlier entry for the day, so
        # the log is appended instead and each entry is separated.
        existing_bytes = path.stat().st_size if path.is_file() else 0
        with open(path, "a", encoding="utf-8", newline="") as artifact_file:
            if existing_bytes:
                artifact_file.write(_cycle_entry_separator(path, slug))
            artifact_file.write(content)
    else:
        # Outlines, drafts, social posts and the dashboard SHOULD be
        # overwritten: revised state replaces the older snapshot.
        with open(path, "w", encoding="utf-8", newline="") as artifact_file:
            artifact_file.write(content)
    return {"path": str(path), "bytes": path.stat().st_size, "kind": kind}
