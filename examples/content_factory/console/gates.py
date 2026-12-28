"""Turn raw ``pending_elicitations`` entries into reviewable gate cards.

The console's reason for existing is that you can see *what* you are approving.
The policy does not supply the draft: ``publish_gate`` returns only a reason
string, and the framework fills ``content_preview`` itself from the tool
arguments. So the slug is recovered from the call, and the draft is then read
off disk by the console.

Three gates matter to the factory, but this module renders **any** pending
elicitation. Two other policies in the same bundle also ASK --
``user_daily_cost_budget`` at its spend thresholds, and
``sys_scheduled_task_create`` on the first turn of a session -- and a queue that
only understood the three content gates would silently drop those, leaving a
turn parked with nothing on screen to answer.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# Default ask_timeout in the framework: one day. A card older than this has
# already expired into a fail-closed deny.
DEFAULT_ASK_TIMEOUT_S = 86_400

# Which factory gate a tool call corresponds to, for labelling only. Routing is
# the policy's job; this is presentation.
#: The social-copy review gate's tool. Staging social copy is free (R7 ALLOWs
#: for an approved slug), so without an explicit call like this one the human
#: never sees the copy before it ships: four social files reached disk with zero
#: approvals, which is what this gate exists to prevent.
_SOCIAL_REVIEW_TOOL = "request_social_approval"

#: The outline review gate's tool. Staging an outline is free, so as with social
#: copy the human would otherwise never see the angle before a draft was paid
#: for. This is the cheap rejection point the cycle previously lacked.
_OUTLINE_REVIEW_TOOL = "request_outline_approval"

#: Recover a tool from a policy reason that does not name it. Ordered: the
#: first match wins, so the most specific phrases come first.
_TOOL_BY_PHRASE = (
    ("social copy of", _SOCIAL_REVIEW_TOOL),
    ("approval required for the social copy", _SOCIAL_REVIEW_TOOL),
    ("outline of", _OUTLINE_REVIEW_TOOL),
    ("approval required for the outline", _OUTLINE_REVIEW_TOOL),
    ("short-form post", "post_social"),
    ("about to publish", "publish_content"),
)

#: Every tool name the recovery loop below may find in a policy reason.
#:
#: Deliberately NOT the keys of ``_GATE_LABELS``. It used to iterate those, so
#: removing the dead GATE 2 entries would also have removed ``save_artifact``
#: and ``sys_session_send`` from tool-name recovery -- and ``_review_docs``
#: branches on ``tool``, so such a card would have rendered no artifact at all,
#: which is the failure this module's own comments call the dangerous one.
#: Neither tool can raise a card today (R6 and R7 only ALLOW or DENY), so this
#: costs nothing now and keeps a future ASK on either from showing a blank card.
_TOOLS_IN_REASON = (
    "update_backlog", _OUTLINE_REVIEW_TOOL, _SOCIAL_REVIEW_TOOL,
    "sys_session_send", "save_artifact", "publish_content", "post_social",
)

_GATE_LABELS = {
    ("update_backlog", "APPROVED"): ("GATE 1", "draft approval"),
    (_OUTLINE_REVIEW_TOOL, None): ("GATE 0", "outline approval"),
    (_SOCIAL_REVIEW_TOOL, None): ("GATE 2b", "social copy approval"),
    ("publish_content", None): ("GATE 3", "publish"),
    ("post_social", None): ("GATE 3", "outbound post"),
}

_SLUG_IN_PROSE = re.compile(r"[`'\"]([a-z0-9]+(?:-[a-z0-9]+){1,})[`'\"]")


@dataclass
class ReviewDoc:
    """One on-disk artifact a gate card should show.

    Social copy comes in two variants, so a single gate can need two of these.
    ``label`` is what the expander is titled with (``draft``, ``x``,
    ``linkedin``).
    """

    path: Path
    text: str
    label: str = ""


#: Which artifact kind each guarded tool is really asking about. Before this
#: existed, every card read ``kind="draft"``, so a social gate rendered the blog
#: post instead of the copy being approved -- the human would have signed off on
#: text they were never shown.
_REVIEW_KIND = {
    "update_backlog": ("draft", ""),      # gate 1: the signed draft
    "sys_session_send": ("draft", ""),    # gate 2: what is sent to social_writer
    "publish_content": ("draft", ""),     # gate 3: the article being published
}


def _review_docs(tool: str, arguments: dict, slug: str, content_root,
                 artifact_path, social_variants=("x", "linkedin")):
    """Resolve the artifacts a gate is about, in display order."""
    if not slug or content_root is None or artifact_path is None:
        return []

    wanted: list[tuple[str, str]] = []
    if tool == "save_artifact":
        kind = str(arguments.get("kind") or "").strip().lower()
        variant = str(arguments.get("variant") or "").strip().lower()
        if kind == "social":
            # The staged variant if named, otherwise both.
            wanted = ([("social", variant)] if variant
                      else [("social", v) for v in social_variants])
        else:
            wanted = [(kind or "draft", "")]
    elif tool == "post_social":
        # One channel per call; show that channel's copy, not the article.
        channel = str(arguments.get("channel") or "").strip().lower()
        wanted = ([("social", channel)] if channel
                  else [("social", v) for v in social_variants])
    elif tool == _SOCIAL_REVIEW_TOOL:
        # The whole point of this gate: both variants, side by side.
        wanted = [("social", v) for v in social_variants]
    elif tool == _OUTLINE_REVIEW_TOOL:
        # Gate 0 reviews the outline, never the draft -- a draft does not exist
        # yet, and showing one would be showing a different slug's work.
        wanted = [("outline", "")]
    elif tool in _REVIEW_KIND:
        wanted = [_REVIEW_KIND[tool]]
    else:
        # Show NOTHING rather than guess. This used to default to
        # ``kind="draft"``, so a gate whose tool could not be identified
        # rendered the blog article: a human approving social copy was shown
        # the post instead and reasonably read the card as a blog
        # re-approval. An unlabelled card with no document is confusing; one
        # showing the wrong document is dangerous.
        return []

    docs = []
    for kind, variant in wanted:
        path = artifact_path(content_root, kind, slug, variant) if variant \
            else artifact_path(content_root, kind, slug)
        if path is None or not Path(path).is_file():
            continue
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError:
            text = ""
        docs.append(ReviewDoc(path=Path(path), text=text,
                              label=variant or kind))
    return docs


@dataclass
class GateCard:
    """One pending approval, ready to render."""

    elicitation_id: str
    session_id: str
    message: str
    policy_name: str = ""
    policy_names: list[str] = field(default_factory=list)
    phase: str = ""
    tool: str = ""
    slug: str = ""
    arguments: dict = field(default_factory=dict)
    content_preview: str = ""
    gate_label: str = ""
    gate_kind: str = ""
    reviewed: list = field(default_factory=list)
    raised_at: datetime | None = None
    #: The slug whose SESSION raised this, which is not always ``slug``.
    #: A cost-budget or scheduled-task ASK carries no slug of its own, and with
    #: one session per slug three of them can be waiting at once -- this is what
    #: tells otherwise-identical cards apart. Presentational only; nothing
    #: routes on it.
    owner_slug: str = ""

    # ``draft_path`` / ``draft_text`` are kept as the first reviewed document so
    # existing callers and tests keep working; new code should read ``reviewed``,
    # which can hold two social variants.
    @property
    def draft_path(self) -> Path | None:
        return self.reviewed[0].path if self.reviewed else None

    @property
    def draft_text(self) -> str:
        return self.reviewed[0].text if self.reviewed else ""

    @property
    def is_factory_gate(self) -> bool:
        return bool(self.gate_label)

    @property
    def title(self) -> str:
        if self.gate_label and self.tool:
            return f"{self.gate_label} - {self.tool}"
        return self.tool or self.policy_name or "Approval required"

    def age_seconds(self, now: datetime | None = None) -> float | None:
        if self.raised_at is None:
            return None
        return ((now or datetime.now(timezone.utc)) - self.raised_at).total_seconds()

    def age_note(self, now: datetime | None = None) -> str:
        """Human age plus the auto-deny deadline.

        A park that is never answered times out stamped ``unanswered``, which is
        a deny. Showing the remaining time makes that deadline visible instead
        of a surprise.
        """
        age = self.age_seconds(now)
        if age is None:
            return "waiting"
        remaining = DEFAULT_ASK_TIMEOUT_S - age
        if remaining <= 0:
            return f"waiting {_duration(age)} - past the {_duration(DEFAULT_ASK_TIMEOUT_S)} timeout, likely already denied"
        return f"waiting {_duration(age)} - auto-denies in {_duration(remaining)}"


def _duration(seconds: float) -> str:
    seconds = int(max(seconds, 0))
    if seconds < 60:
        return f"{seconds}s"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {sec:02d}s"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes:02d}m"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours:02d}h"


def _parse_preview(preview: str) -> dict:
    """Decode ``content_preview`` into tool name and arguments, if possible.

    The framework fills this field three different ways, so all three are
    handled rather than assuming one:

    * the native-harness hook path writes ``json.dumps({"name", "arguments"})``
    * the relay tool-call path writes the raw arguments JSON, with **no** tool
      name at all
    * the executor adapter writes ``tool_name(<truncated preview>)``

    Everything is also truncated to 1024 characters, so a long argument blob can
    arrive as invalid JSON. That degrades to an empty dict rather than raising.
    """
    if not preview:
        return {}
    text = preview.strip()

    # tool_name(...) from the executor adapter
    match = re.match(r"^([A-Za-z_][\w.]*)\((.*)\)$", text, re.S)
    if match:
        inner = match.group(2)
        try:
            args = json.loads(inner)
        except ValueError:
            args = {}
        return {"name": match.group(1), "arguments": args if isinstance(args, dict) else {}}

    try:
        payload = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(payload, dict):
        return {}
    if "arguments" in payload or "name" in payload:
        args = payload.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        return {
            "name": str(payload.get("name") or ""),
            "arguments": args if isinstance(args, dict) else {},
        }
    # Relay path: the body IS the arguments, with no tool name.
    return {"name": "", "arguments": payload}


def _slug_from_prose(message: str) -> str:
    """Last resort: pull a slug out of the policy's reason text.

    Needed only for gate 2, where ``publish_gate`` names the approved slugs in
    prose rather than in the tool arguments. Requires at least one hyphen, so an
    ordinary quoted word is not mistaken for a slug.
    """
    for candidate in _SLUG_IN_PROSE.findall(message or ""):
        return candidate
    return ""


def _gate_for(tool: str, arguments: dict) -> tuple[str, str]:
    status = arguments.get("status")
    key = (tool, status if (tool, status) in _GATE_LABELS else None)
    return _GATE_LABELS.get(key, ("", ""))


def _timestamp(event: dict, params: dict) -> datetime | None:
    for source in (params, event):
        for key in ("raised_at", "created_at", "timestamp", "utc_timestamp"):
            raw = source.get(key)
            if not isinstance(raw, str):
                continue
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                continue
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def to_card(event: dict, session_id: str, content_root: Path | None = None,
            artifact_path=None,
            social_variants=("x", "linkedin"), owner_slug: str = "") -> GateCard:
    """Build a :class:`GateCard` from one ``response.elicitation_request``.

    :param event: The raw event dict from ``pending_elicitations``.
    :param session_id: The session being polled. Used as the resolve target
        unless the event names a different one -- mirrored child-session prompts
        carry ``target_session_id``, and resolving those against the parent
        would answer the wrong prompt.
    :param content_root: Factory root, for reading the draft off disk.
    :param artifact_path: ``content_store.artifact_path``, injected so this
        module stays importable without the factory bundle on ``sys.path``.
    """
    params = event.get("params") if isinstance(event.get("params"), dict) else {}
    params = params or {}
    message = str(params.get("message") or event.get("message") or "")
    preview = str(params.get("content_preview") or event.get("content_preview") or "")

    parsed = _parse_preview(preview)
    arguments = parsed.get("arguments") or {}
    tool = parsed.get("name") or ""

    # The relay path omits the tool name, so fall back to the policy's reason,
    # which names the tool for every factory gate.
    if not tool:
        for candidate in _TOOLS_IN_REASON:
            if candidate and candidate in message:
                tool = candidate
                break
    if not tool:
        # Last resort, by distinctive phrase rather than tool name, so a reason
        # reworded without its tool name still resolves instead of falling
        # through to "unknown" and showing no document at all.
        for needle, fallback in _TOOL_BY_PHRASE:
            if needle in message:
                tool = fallback
                break

    slug = str(arguments.get("slug") or "") or _slug_from_prose(message)
    gate_label, gate_kind = _gate_for(tool, arguments)

    card = GateCard(
        elicitation_id=str(event.get("elicitation_id") or event.get("id") or ""),
        session_id=str(params.get("target_session_id") or session_id),
        message=message,
        policy_name=str(params.get("policy_name") or ""),
        policy_names=list(params.get("policy_names") or []),
        phase=str(params.get("phase") or ""),
        tool=tool,
        slug=slug,
        arguments=arguments,
        content_preview=preview,
        gate_label=gate_label,
        gate_kind=gate_kind,
        raised_at=_timestamp(event, params),
    )

    card.reviewed = _review_docs(
        tool, arguments, slug, content_root, artifact_path,
        social_variants=social_variants,
    )
    return card


def sort_cards(cards: list) -> None:
    """Oldest first, in place. ``None`` last rather than first.

    Factored out of ``cards_from_snapshot`` so a list MERGED from several
    sessions sorts by the same rule. Sorting only within each snapshot and then
    concatenating would silently order the panel by session instead of by age,
    which is the one thing the operator is reading it for.
    """
    cards.sort(key=lambda c: (c.raised_at is None,
                              c.raised_at or datetime.now(timezone.utc)))


def cards_from_snapshot(snapshot: dict, session_id: str, content_root: Path | None = None,
                        artifact_path=None,
                        social_variants=("x", "linkedin"),
                        owner_slug: str = "") -> list[GateCard]:
    """Every pending gate in a session snapshot, oldest first."""
    pending = snapshot.get("pending_elicitations")
    if not isinstance(pending, list):
        return []
    cards = [
        to_card(event, session_id, content_root, artifact_path,
                social_variants=social_variants, owner_slug=owner_slug)
        for event in pending
        if isinstance(event, dict)
    ]
    sort_cards(cards)
    return cards
