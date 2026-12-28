"""Submit staged social copy for human approval, and report the verdict back.

**Why this tool exists.** Staging social copy is free: gate 2 approves the
*delegation* to ``social_writer`` before any copy exists, and R7 then ALLOWs
``save_artifact(kind="social")`` for an already-approved slug on purpose, so
one article's copy does not turn into three prompts. The consequence was that
nobody ever saw the copy. Four social files reached
``artifacts/social/`` with zero approvals recorded against them, and the only
human look at the text came at gate 3, bundled with the irreversible decision
to post it.

This call is the missing sign-off. It is the social-copy twin of gate 1's
``update_backlog(status="APPROVED")`` write: a cheap, explicit call on a
*finished* artifact whose whole purpose is to raise one approval card. The
policy (``publish_gate``, rule R8) ASKS on it, with both variants in the
preview, and records the slug on approval. ``post_social`` is then DENIED for a
slug whose copy was never approved.

The tool itself writes nothing and ships nothing. It reads what is on disk and
returns it, so the text in the approval card is the text on disk rather than
whatever the supervisor believes it staged.
"""

from __future__ import annotations

from omnigent_client.tools import tool

# See read_artifact.py for why the import is shaped this way: every file in this
# directory is imported as a tool, and the runner's sys.path makes neither a
# sibling nor a relative import resolve.
try:
    from examples.content_factory import content_store as cs
except ImportError:  # pragma: no cover - depends on how the runner was started
    import sys as _sys
    from pathlib import Path as _Path

    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))
    import content_store as cs


@tool
def request_social_approval(slug: str) -> dict:
    """Ask the human to approve the staged social copy for one article.

    Call this after both variants are staged and before the cycle log. It is
    guarded: the policy raises an approval card showing both variants, so do
    not treat your own reading of the copy as the approval. If the human
    declines, their reason comes back to you in the denial; send that reason to
    ``social_writer``, re-stage the revised copy, and call this again.

    :param slug: Backlog slug whose social copy should be reviewed.
    :returns: The staged variants read fresh from disk, plus which of
        ``content_store.SOCIAL_VARIANTS`` are missing. On approval the caller
        may proceed to the cycle log and gate 3; a denial carries the human's
        reason.
    """
    slug = (slug or "").strip()
    if not slug:
        return {"error": "slug is required"}

    root = cs.content_root()
    variants: dict[str, str] = {}
    missing: list[str] = []
    for variant in cs.SOCIAL_VARIANTS:
        path = cs.artifact_path(root, "social", slug, variant)
        if path is None or not path.is_file():
            missing.append(variant)
            continue
        try:
            variants[variant] = path.read_text(encoding="utf-8")
        except OSError as error:
            return {"error": f"Unable to read {variant} copy for {slug}: {error}"}

    if not variants:
        # Nothing to approve is a failure, not an empty success: approving an
        # absent artifact would record a sign-off on text that does not exist.
        return {
            "error": (
                f"No social copy is staged for '{slug}'. Stage it with "
                f"save_artifact(kind='social', slug='{slug}', variant=...) "
                f"before requesting approval."
            ),
            "missing": missing,
        }

    return {
        "slug": slug,
        "variants": variants,
        "missing": missing,
        "reviewed_paths": [
            str(cs.artifact_path(root, "social", slug, variant))
            for variant in variants
        ],
    }
