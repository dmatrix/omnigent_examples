"""Record a simulated social-media post without making a network request."""

from __future__ import annotations

import json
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
def post_social(slug: str, channel: str) -> dict:
    """Simulate posting a staged social artifact to a channel.

    :param slug: Backlog slug associated with the social post.
    :param channel: Social channel: x or linkedin.
    :returns: A simulated egress record.
    """
    if channel not in cs.SOCIAL_VARIANTS:
        return {"error": f"channel must be {' or '.join(cs.SOCIAL_VARIANTS)}"}

    root = cs.content_root()
    social_path = cs.artifact_path(root, "social", slug, channel)
    try:
        body = social_path.read_text(encoding="utf-8")
    except OSError as error:
        return {"error": f"Unable to read staged {channel} post for {slug}: {error}"}

    record_path = cs.posted_receipt_path(root, slug, channel)
    record_path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "channel": channel,
        "slug": slug,
        "utc_timestamp": datetime.now(timezone.utc).isoformat(),
        "body": body,
    }
    with open(record_path, "w", encoding="utf-8", newline="") as record_file:
        json.dump(record, record_file, indent=2)
        record_file.write("\n")
    return {"slug": slug, "channel": channel, "simulated": True, "record": str(record_path)}
