"""Read content-factory backlog entries from the local Markdown backlog."""

from __future__ import annotations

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


# ``_article_ceiling`` used to live here, reporting publish_gate's
# ``max_articles_per_cycle`` to the supervisor. It is gone along with the rule:
# the agent should not be told about a limit it no longer enforces. The daily
# article ceiling is now the console's, counted from disk receipts so it can see
# every session -- which the per-session policy record never could.


@tool
def read_backlog(status: str = "READY", limit: int = 1, include_artifacts: bool = False) -> dict:
    """Read backlog entries filtered by status.

    :param status: Backlog status to include.
    :param limit: Maximum number of matching entries to return.
    :param include_artifacts: Return the all-entry disk dashboard instead of a
        filtered backlog result. The dashboard has ``entries`` in file order,
        ``published_article_count`` based on durable ``<slug>.md`` files, and
        ``utc_date``.
    :returns: Matching entries and counts by status.
    """
    root = cs.content_root()
    try:
        items = cs.read_backlog_entries(root)
    except OSError as error:
        return {"error": f"Unable to read backlog: {error}"}

    if include_artifacts:
        return cs.dashboard_snapshot(root, items=items)

    return {
        "items": [item for item in items if item.get("status") == status][:limit],
        "counts": cs.status_counts(items),
    }
