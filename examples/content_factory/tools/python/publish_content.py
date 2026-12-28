"""Promote staged content-factory artifacts into the local published directory."""

from __future__ import annotations

import json
import shutil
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


@tool
def publish_content(slug: str) -> dict:
    """Publish a staged draft and social posts to the local published directory.

    Also writes a ``published.json`` receipt beside the copies. The receipt
    exists because the publish gate's R3 admits a slug to the daily ceiling on
    its *first* successful guarded call: a ``publish_content`` with no
    ``post_social`` consumes a ceiling slot while leaving no timestamped trace,
    so a disk-derived "shipped today" count would miss it. ``shutil.copyfile``
    copies contents only, so destination mtimes cannot stand in -- they record
    the last copy or manual edit, not the ship.

    :param slug: Backlog slug whose staged artifacts should be published.
    :returns: The slug, the paths of promoted artifacts, and the receipt path.
    """
    root = cs.content_root()
    draft_path = cs.artifact_path(root, "draft", slug)
    if draft_path is None or not draft_path.is_file():
        return {"error": f"Draft artifact not found for slug: {slug}"}

    # linkedin before x, as before, so the returned order is stable.
    social_paths = [cs.artifact_path(root, "social", slug, variant) for variant in ("linkedin", "x")]
    source_paths = [draft_path, *[p for p in social_paths if p is not None]]
    existing_paths = [path for path in source_paths if path.is_file()]

    destination = cs.published_dir(root, slug)
    destination.mkdir(parents=True, exist_ok=True)
    published = []
    for source_path in existing_paths:
        target_path = destination / source_path.name
        shutil.copyfile(source_path, target_path)
        published.append(str(target_path))

    receipt_path = cs.published_receipt_path(root, slug)
    receipt = {
        "slug": slug,
        "utc_timestamp": datetime.now(timezone.utc).isoformat(),
        "published": [str(p) for p in published],
    }
    with open(receipt_path, "w", encoding="utf-8", newline="") as receipt_file:
        json.dump(receipt, receipt_file, indent=2)
        receipt_file.write("\n")

    return {"slug": slug, "published": published, "receipt": str(receipt_path)}
