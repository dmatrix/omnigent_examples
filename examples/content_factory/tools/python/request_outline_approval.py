"""Submit a staged outline for human approval, and report the verdict back.

**Why this tool exists.** Drafting is the expensive step. Before this gate, the
first human decision in a cycle arrived only after a full draft and an editor
loop had already been paid for, so a wrong *angle* cost the same as a wrong
sentence. One slug in this repo ran 22 editor rounds and $61 without ever
passing review, because nothing earlier in the cycle let a human say "wrong
angle, start over".

This call is that earlier say. It is the outline twin of gate 2b's
``request_social_approval``: a cheap, explicit call on a *finished* artifact
whose only job is to raise one approval card. The policy (``publish_gate``, rule
R10) ASKS on it with the outline in the preview, and records the slug on
approval. ``save_artifact(kind="draft")`` is then DENIED (R11) for a slug whose
outline was never approved, so the gate is enforced by policy rather than by the
supervisor remembering to ask.

The tool itself writes nothing and drafts nothing. It reads what is on disk and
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
def request_outline_approval(slug: str) -> dict:
    """Ask the human to approve the staged outline for one article.

    Call this after the outline is staged and before any drafting. It is
    guarded: the policy raises an approval card showing the outline, so do not
    treat your own reading of it as the approval. If the human declines, their
    reason comes back to you; send that reason to ``blog_writer``, re-stage the
    revised outline, and call this again.

    :param slug: Backlog slug whose outline should be reviewed.
    :returns: The staged outline read fresh from disk, plus its path. On
        approval the caller may write ``OUTLINED`` and proceed to drafting; a
        denial carries the human's reason.
    """
    slug = (slug or "").strip()
    if not slug:
        return {"error": "slug is required"}

    root = cs.content_root()
    path = cs.artifact_path(root, "outline", slug)
    if path is None:
        return {"error": f"Could not resolve an outline path for '{slug}'."}

    if not path.is_file():
        # Nothing to approve is a failure, not an empty success: approving an
        # absent artifact would record a sign-off on text that does not exist.
        return {
            "error": (
                f"No outline is staged for '{slug}'. Stage it with "
                f"save_artifact(kind='outline', slug='{slug}', content=...) "
                f"before requesting approval."
            ),
            "missing": ["outline"],
        }

    try:
        outline = path.read_text(encoding="utf-8")
    except OSError as error:
        return {"error": f"Unable to read the outline for {slug}: {error}"}

    if not outline.strip():
        return {
            "error": (
                f"The outline staged for '{slug}' is empty. Re-stage it before "
                f"requesting approval."
            ),
            "missing": ["outline"],
        }

    return {
        "slug": slug,
        "outline": outline,
        "missing": [],
        "reviewed_paths": [str(path)],
    }
