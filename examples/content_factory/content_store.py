"""Shared, root-parameterised access to the content factory's on-disk state.

One implementation of "where do artifacts live" and "what is in the backlog",
used by both the six Omnigent tools in ``tools/python/`` and the Streamlit
console in ``console/``. Before this module they were separate copies of the
same conventions, and they silently disagreed: ``read_artifact`` looked for
``artifacts/<slug>-draft.md`` while ``save_artifact`` wrote
``artifacts/drafts/<slug>.md``, so the gate-2 re-read of a human-edited draft
always failed. :func:`artifact_path` is the single table that makes that class
of bug impossible.

**Stdlib only, and deliberately no ``omnigent_client`` import.** The console
imports this without the Omnigent client installed, and the module must stay
cheap to import because the framework imports every file in ``tools/python/``
at agent load time. It lives at the bundle root rather than in ``tools/python/``
precisely so tool auto-discovery does not try to treat it as a tool.

**The content root never comes from ``__file__``.** In a runner, this file
resolves inside the extracted agent-cache copy of the bundle, which holds a
frozen snapshot of ``backlog.md`` and ``artifacts/``. Reading from there would
show stale state and write into a temp directory that is later discarded. The
root comes from ``CONTENT_FACTORY_ROOT`` or, failing that, the process cwd --
which is the session ``workspace`` the runner is spawned in.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

#: Where the factory sits relative to the repo root, when discovered via cwd.
DEFAULT_RELATIVE = ("examples", "content_factory")

#: Backlog statuses ``update_backlog`` accepts, in lifecycle order.
#: ``OUTLINED`` means a human approved the angle at the outline gate.
#: ``EDITED`` is legal but unused.
VALID_STATUSES = ("READY", "OUTLINED", "DRAFTED", "EDITED", "APPROVED", "PUBLISHED")

#: The two social channels the factory stages and posts to.
SOCIAL_VARIANTS = ("x", "linkedin")

#: Artifact kinds ``save_artifact`` writes and ``read_artifact`` reads.
ARTIFACT_KINDS = ("cycle", "outline", "draft", "social", "dashboard")

ENV_ROOT = "CONTENT_FACTORY_ROOT"


# ── roots and paths ────────────────────────────────────────────────────────


def content_root() -> Path:
    """
    The directory holding ``backlog.md`` and ``artifacts/``.

    ``CONTENT_FACTORY_ROOT`` wins when set, so the console and a hosted
    deployment can point at a tree that is not under the process cwd. Otherwise
    it is derived from the cwd, preserving the behaviour every tool had before
    this module existed.

    :returns: Absolute path to the content root. Not checked for existence --
        callers that care use :func:`is_initialised`.
    """
    override = os.environ.get(ENV_ROOT)
    if override:
        return Path(override).expanduser().resolve()
    return Path(os.getcwd(), *DEFAULT_RELATIVE)


def backlog_path(root: Path | None = None) -> Path:
    """:returns: Path to ``backlog.md`` under *root*."""
    return (root or content_root()) / "backlog.md"


def artifacts_root(root: Path | None = None) -> Path:
    """:returns: Path to the ``artifacts/`` directory under *root*."""
    return (root or content_root()) / "artifacts"


def config_path(root: Path | None = None) -> Path:
    """:returns: Path to the supervisor's ``config.yaml`` under *root*."""
    return (root or content_root()) / "config.yaml"


def is_initialised(root: Path | None = None) -> bool:
    """Whether *root* looks like a content factory (has a backlog)."""
    return backlog_path(root).is_file()


def utc_today() -> str:
    """:returns: Today's UTC date as ``YYYY-MM-DD``."""
    return datetime.now(timezone.utc).date().isoformat()


def artifact_path(
    root: Path | None,
    kind: str,
    slug: str,
    variant: str = "",
    utc_date: str | None = None,
) -> Path | None:
    """
    Resolve one artifact's path. **The single path table.**

    Both ``save_artifact`` and ``read_artifact`` call this, which is what keeps
    writes and reads at the same location. Changing a convention here changes it
    for both; there is no second copy to forget.

    :param root: Content root, or ``None`` to derive it.
    :param kind: One of :data:`ARTIFACT_KINDS`.
    :param slug: Backlog slug. Ignored for ``dashboard`` and ``cycle``.
    :param variant: Required for ``social``; one of :data:`SOCIAL_VARIANTS`.
    :param utc_date: Override the date for ``cycle``, for tests. Defaults to
        today in UTC.
    :returns: The path, or ``None`` when the request is not well-formed -- an
        unknown *kind*, or ``social`` without a legal *variant*. ``None`` means
        "bad request", never "missing file"; callers report it as an error
        rather than as a failed read.
    """
    artifacts = artifacts_root(root)
    if kind == "cycle":
        return artifacts / "cycles" / f"{utc_date or utc_today()}-cycle.md"
    if kind == "outline":
        return artifacts / "outlines" / f"{slug}.md"
    if kind == "draft":
        return artifacts / "drafts" / f"{slug}.md"
    if kind == "social" and variant in SOCIAL_VARIANTS:
        return artifacts / "social" / f"{slug}-{variant}.md"
    if kind == "dashboard":
        return artifacts / "dashboard.md"
    return None


def published_dir(root: Path | None, slug: str) -> Path:
    """:returns: ``artifacts/published/<slug>/``, where shipped copies land."""
    return artifacts_root(root) / "published" / slug


def posted_receipt_path(root: Path | None, slug: str, channel: str) -> Path:
    """:returns: ``published/<slug>/posted-<channel>.json``."""
    return published_dir(root, slug) / f"posted-{channel}.json"


def published_receipt_path(root: Path | None, slug: str) -> Path:
    """:returns: ``published/<slug>/published.json`` -- the publish receipt."""
    return published_dir(root, slug) / "published.json"


# ── backlog ───────────────────────────────────────────────────────────────


def parse_backlog(content: str) -> list[dict]:
    """
    Parse the backlog Markdown into entries, in file order.

    Each ``## <slug>`` section yields a dict with ``slug`` and ``sources``
    always present, plus ``status``, ``title`` and ``summary`` when given.
    """
    items: list[dict] = []
    for section in re.split(r"(?m)^## ", content)[1:]:
        lines = section.splitlines()
        if not lines:
            continue
        item: dict = {"slug": lines[0].strip(), "sources": []}
        in_sources = False
        for line in lines[1:]:
            if line.startswith("- sources:"):
                in_sources = True
                continue
            if in_sources and line.startswith("  - "):
                item["sources"].append(line[4:].strip())
                continue
            in_sources = False
            match = re.match(r"- (status|title|summary):\s*(.*)$", line)
            if match:
                item[match.group(1)] = match.group(2).strip()
        items.append(item)
    return items


def read_backlog_entries(root: Path | None = None) -> list[dict]:
    """
    Parse ``backlog.md`` under *root*.

    :raises OSError: When the backlog cannot be read. Callers that must not
        raise (the tools) catch it and report an error dict.
    """
    return parse_backlog(backlog_path(root).read_text(encoding="utf-8"))


def status_counts(items: list[dict]) -> dict[str, int]:
    """:returns: Count of entries per status, including the empty status."""
    counts: dict[str, int] = {}
    for item in items:
        key = item.get("status", "")
        counts[key] = counts.get(key, 0) + 1
    return counts


# ── the article ceiling, read from publish_gate's own argument ────────────

# Key path from the top of config.yaml down to publish_gate's arguments. Walked
# one level at a time so the ceiling is read from publish_gate's own argument
# and nowhere else.


def _tab_indented(lines: list[str]) -> bool:
    """Whether any content line is indented with a tab.

    Tabs are not legal YAML indentation, so a file using them is one a real
    parser rejects. The indent walk measures leading whitespace by character
    count and would otherwise read such a file happily -- reporting a ceiling
    out of a config that could never load. Checked once before descending.

    Only leading whitespace counts: a tab inside a value or a comment is fine.
    Whitespace-only lines are blank lines in YAML and carry no indentation.
    """
    for line in lines:
        if not line.strip():
            continue
        if "\t" in line[: len(line) - len(line.lstrip())]:
            return True
    return False


def _block_level(block: list[str]) -> int | None:
    """The indent of *block*'s own mapping level: its first content line.

    Blank and comment lines carry no level, so they are skipped. ``None`` for a
    block with no content at all.
    """
    for line in block:
        if line.strip() and not line.lstrip().startswith("#"):
            return len(line) - len(line.lstrip())
    return None


def _child_lines(block: list[str], key: str) -> list[str] | None:
    """Return the lines nested under mapping entry *key* within *block*.

    Reads the key structure by indentation only -- no values are interpreted.
    The block's own level is the indent of its first content line; siblings sit
    at that indent, children are the more-indented lines that follow a matched
    key. Blank and comment lines are carried through rather than ending a block,
    so a commented argument is still found.

    Scoping, not searching, is the point: a key is matched only at this level,
    so `max_articles_per_cycle` inside a `prompt:` block scalar, or under a
    policy that merely resembles `publish_gate`, is never reached.

    :param block: Lines of one YAML mapping block.
    :param key: The mapping key to descend into.
    :returns: The child lines, or ``None`` when *key* is absent at this level.
    """
    level = _block_level(block)
    if level is None:
        return None
    for index, line in enumerate(block):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if indent > level:
            continue
        if indent < level:
            break
        if line.strip().split(":", 1)[0].strip() != key:
            continue
        children = []
        for child in block[index + 1 :]:
            if not child.strip() or child.lstrip().startswith("#"):
                children.append(child)
                continue
            if len(child) - len(child.lstrip()) <= indent:
                break
            children.append(child)
        return children
    return None


# ``article_ceiling`` used to live here: it descended config.yaml to read
# publish_gate's ``max_articles_per_cycle``. Both are gone. The daily article
# ceiling is no longer a policy argument, because the policy could not enforce
# it once a cycle ran one session per slug -- every publish_gate record lives in
# per-session ``session_state``, so each session counted only its own article.
# The limit moved to the console (``FACTORY_MAX_ARTICLES_PER_DAY``), which
# counts the DISK receipts ``shipped_today`` reads and therefore sees every
# session. Nothing in this module reports a ceiling now; the console owns it.




def _existing_names(directory: Path) -> list[str]:
    try:
        return sorted(p.name for p in directory.iterdir() if p.is_file())
    except OSError:
        return []


def dashboard_snapshot(root: Path | None = None, items: list[dict] | None = None) -> dict:
    """Build the read-only all-time artifact view for every backlog entry.

    :param root: Content root, or ``None`` to derive it.
    :param items: Pre-parsed backlog entries, to avoid re-reading the file.
        Parsed from disk when omitted.
    :returns: ``entries`` in file order, ``published_article_count`` based on
        durable ``<slug>.md`` files, and ``utc_date``. No ceiling: that is the
        console's to report now, counted from the disk receipts
        :func:`shipped_today` reads.
    """
    if items is None:
        try:
            items = read_backlog_entries(root)
        except OSError:
            items = []
    artifacts = artifacts_root(root)
    entries = []
    published_article_count = 0
    for item in items:
        slug = item["slug"]
        pub_dir = published_dir(root, slug)
        published_files = _existing_names(pub_dir)
        social_variants = [
            channel
            for channel in SOCIAL_VARIANTS
            if (artifacts / "social" / f"{slug}-{channel}.md").is_file()
        ]
        posted_channels = [
            channel
            for channel in SOCIAL_VARIANTS
            if (pub_dir / f"posted-{channel}.json").is_file()
        ]
        # This counts durable article files, not the policy's session-scoped R3
        # admission set. R3 admits a slug after any first successful guarded call.
        if f"{slug}.md" in published_files:
            published_article_count += 1
        entries.append(
            {
                "slug": slug,
                "title": item.get("title", ""),
                "status": item.get("status", ""),
                "artifacts": {
                    "outline": (artifacts / "outlines" / f"{slug}.md").is_file(),
                    "draft": (artifacts / "drafts" / f"{slug}.md").is_file(),
                    "social_variants": social_variants,
                    "published_files": published_files,
                    "posted_channels": posted_channels,
                },
            }
        )

    snapshot = {
        "entries": entries,
        "published_article_count": published_article_count,
        "utc_date": utc_today(),
    }
    return snapshot


# ── shipped today, derived from disk receipts ─────────────────────────────


def _receipt_date(path: Path) -> str | None:
    """The UTC date from a receipt's ``utc_timestamp``, or ``None``."""
    try:
        stamp = json.loads(path.read_text(encoding="utf-8")).get("utc_timestamp")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(stamp, str) or len(stamp) < 10:
        return None
    # The stamp is an ISO-8601 UTC timestamp written by the tool itself; its
    # leading date is the day it shipped. Parsed by slice rather than
    # fromisoformat so an unexpected suffix degrades to None, not an exception.
    date = stamp[:10]
    return date if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) else None


def shipped_today(root: Path | None = None, utc_date: str | None = None) -> dict[str, dict]:
    """
    Which slugs have a shipping receipt dated today, from disk alone.

    The policy's own ceiling counter lives in session state and no REST route
    exposes it, so the console derives what it can and labels it honestly. This
    counts *completed* shipping, keyed on receipts the tools wrote:
    ``posted-<channel>.json`` from ``post_social`` and, when present,
    ``published.json`` from ``publish_content``.

    Deliberately keyed on files, never on directory existence -- an empty
    ``published/<slug>/`` directory exists in this repo right now and means
    nothing shipped. File mtimes are not used either: ``publish_content`` copies
    with ``shutil.copyfile``, so a destination mtime reflects the last copy or
    manual edit, not the ship.

    Known undercount: R3 admits a slug on its *first* successful guarded call,
    so a ``publish_content`` with no ``post_social`` consumes a ceiling slot
    while leaving no ``posted-*`` receipt. ``published.json`` closes that gap
    when ``publish_content`` writes it.

    :returns: ``{slug: {"channels": [...], "published": bool}}`` for slugs
        shipped on *utc_date*. ``len()`` of the result is the slug count.
    """
    day = utc_date or utc_today()
    out: dict[str, dict] = {}
    published_parent = artifacts_root(root) / "published"
    try:
        slug_dirs = sorted(p for p in published_parent.iterdir() if p.is_dir())
    except OSError:
        return out
    for slug_dir in slug_dirs:
        slug = slug_dir.name
        channels = [
            channel
            for channel in SOCIAL_VARIANTS
            if _receipt_date(slug_dir / f"posted-{channel}.json") == day
        ]
        published = _receipt_date(slug_dir / "published.json") == day
        if channels or published:
            out[slug] = {"channels": channels, "published": published}
    return out
