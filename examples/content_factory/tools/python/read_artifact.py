"""Read a staged content-factory artifact back from the local artifacts directory."""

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


@tool
def read_artifact(slug: str, kind: str, variant: str = "") -> str:
    """Read a staged artifact from disk and return its content.

    Resolves through ``content_store.artifact_path`` -- the same table
    ``save_artifact`` writes through, which is what keeps reads and writes at
    the same location. They once disagreed for every kind except ``dashboard``,
    which silently broke the gate-2 re-read of a human-edited draft.

    :param slug: Backlog slug, e.g. 'contextual-policies'.
                 Pass 'dashboard' when kind='dashboard'.
    :param kind: Artifact kind: outline, draft, social, cycle, or dashboard.
    :param variant: Required when kind='social' -- 'x' or 'linkedin'.
    :returns: File content as a string, or an error listing files that ARE present.
    """
    root = cs.content_root()
    path = cs.artifact_path(root, kind, slug, variant)

    if path is None:
        if kind == "social":
            return (
                "Error: variant must be 'x' or 'linkedin' when kind='social'; "
                f"got {variant!r}."
            )
        return (
            f"Error: kind must be one of {', '.join(cs.ARTIFACT_KINDS)} "
            f"(social also needs variant x or linkedin); got {kind!r}."
        )

    if path.is_file():
        return path.read_text(encoding="utf-8")

    # Not found -- list what IS there. Recurse, because every kind except
    # ``dashboard`` lives in a subdirectory; a top-level-only listing reports
    # just dashboard.md and hides the files that do exist one level down.
    artifacts = cs.artifacts_root(root)
    present = sorted(str(p.relative_to(artifacts)) for p in artifacts.rglob("*.md"))
    names = present or ["(none)"]
    return f"Artifact not found: {path}\nFiles present in artifacts/: {', '.join(names)}"
