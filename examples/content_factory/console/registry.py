"""Which session owns which slug, and what is still queued.

The console used to hold exactly one session id, in memory and in
``session.json``. Fan-out needs N, so this replaces that scalar with a map from
slug to session plus a queue of slugs waiting for a slot.

**This file is a cache, not the truth.** Every session the console creates
carries a ``slug`` label, so :func:`reconcile` can rebuild the whole map from
``list_sessions`` and losing the file costs nothing. That is deliberate: a
hosted deployment with an ephemeral filesystem keeps working, which was already
the rule for the pin this replaces.

Pure functions over plain dicts -- no Streamlit, no server, no clock beyond
``time.time`` for stamps. Everything that touches the network lives in
``state.py``.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

#: Bumped when the on-disk shape changes. v1 was ``session.json``, a single
#: ``session_id``; v2 is this file.
VERSION = 2

#: How many consecutive dispatch failures before a slug stops being retried.
#: Without a limit a permanently broken slug re-sends every 2s forever and the
#: queue never drains past it.
MAX_ATTEMPTS = 3


@dataclass
class SlugSession:
    """One slug's session."""

    session_id: str
    created_at: float = field(default_factory=time.time)


@dataclass
class Registry:
    """The fleet: who is running, who is waiting, who gave up."""

    #: The slug-less session, if any. Kept so slug-less actions -- the preflight
    #: light, the interrupted-gate resume -- still have one id to name, and so a
    #: v1 pin has somewhere to land during migration.
    anchor: str = ""
    sessions: dict[str, SlugSession] = field(default_factory=dict)
    queue: list[str] = field(default_factory=list)
    #: slug -> last error, for slugs that exhausted ``MAX_ATTEMPTS``. Surfaced
    #: in the UI rather than retried, so a broken slug is visible not invisible.
    failed: dict[str, str] = field(default_factory=dict)
    attempts: dict[str, int] = field(default_factory=dict)

    # -- queries ---------------------------------------------------------

    def session_for(self, slug: str) -> str:
        entry = self.sessions.get(slug)
        return entry.session_id if entry else ""

    def slug_of(self, session_id: str) -> str:
        """Reverse lookup. Needed to route a card's revision back to its slug."""
        for slug, entry in self.sessions.items():
            if entry.session_id == session_id:
                return slug
        return ""

    def session_ids(self) -> list[str]:
        return [e.session_id for e in self.sessions.values() if e.session_id]

    # -- mutations -------------------------------------------------------

    def assign(self, slug: str, session_id: str) -> None:
        self.sessions[slug] = SlugSession(session_id=session_id)
        self.attempts.pop(slug, None)
        self.failed.pop(slug, None)

    def release(self, slug: str) -> None:
        """Forget a finished slug. Does not archive -- that is a server call."""
        self.sessions.pop(slug, None)
        self.attempts.pop(slug, None)

    def enqueue(self, slugs) -> list[str]:
        """Append slugs not already running, queued, or failed. Order kept.

        Returns the ones actually added, so the caller can report honestly
        rather than claiming it queued something it skipped.
        """
        added = []
        for slug in slugs:
            if not slug or slug in self.sessions or slug in self.queue:
                continue
            if slug in self.failed:
                continue
            self.queue.append(slug)
            added.append(slug)
        return added

    def record_failure(self, slug: str, error: str) -> bool:
        """Count a failed dispatch. Returns True once the slug is given up on.

        The slug stays at the head of the queue until then: a transient
        ``OmniError`` should cost a retry, not its place in line.
        """
        count = self.attempts.get(slug, 0) + 1
        self.attempts[slug] = count
        if count >= MAX_ATTEMPTS:
            self.queue = [s for s in self.queue if s != slug]
            self.attempts.pop(slug, None)
            self.failed[slug] = error
            return True
        return False

    def retry(self, slug: str) -> None:
        """Operator action: put a given-up slug back in line."""
        self.failed.pop(slug, None)
        self.attempts.pop(slug, None)
        if slug not in self.queue and slug not in self.sessions:
            self.queue.append(slug)


# -- serialisation ---------------------------------------------------------


def to_payload(reg: Registry, *, server_url: str = "", agent: str = "") -> dict:
    return {
        "version": VERSION,
        "server_url": server_url,
        "agent": agent,
        "updated_at": time.time(),
        "anchor": reg.anchor,
        "sessions": {
            slug: {"session_id": e.session_id, "created_at": e.created_at}
            for slug, e in reg.sessions.items()
        },
        "queue": list(reg.queue),
        "failed": dict(reg.failed),
        "attempts": dict(reg.attempts),
    }


def from_payload(payload: object) -> Registry:
    """Decode, tolerating every shape a hand-edited file can be in.

    Anything unreadable yields an empty registry rather than raising:
    ``reconcile`` rebuilds from the server anyway, so a corrupt cache must
    degrade to "no cache", never to a crash in a 2s fragment.
    """
    if not isinstance(payload, dict):
        return Registry()
    reg = Registry(anchor=str(payload.get("anchor") or ""))
    raw = payload.get("sessions")
    if isinstance(raw, dict):
        for slug, entry in raw.items():
            if not isinstance(entry, dict):
                continue
            sid = str(entry.get("session_id") or "")
            if not slug or not sid:
                continue
            try:
                created = float(entry.get("created_at") or 0.0)
            except (TypeError, ValueError):
                created = 0.0
            reg.sessions[str(slug)] = SlugSession(session_id=sid, created_at=created)
    queue = payload.get("queue")
    if isinstance(queue, list):
        reg.queue = [str(s) for s in queue if s and isinstance(s, str)]
    failed = payload.get("failed")
    if isinstance(failed, dict):
        reg.failed = {str(k): str(v) for k, v in failed.items() if k}
    attempts = payload.get("attempts")
    if isinstance(attempts, dict):
        for slug, count in attempts.items():
            try:
                reg.attempts[str(slug)] = int(count)
            except (TypeError, ValueError):
                continue
    return reg


def migrate_from_pin(pin: object) -> Registry:
    """Adopt a v1 ``session.json`` as the anchor, with NO slug bound to it.

    The pin stores only ``session_id`` -- which slug that session last worked is
    not recorded anywhere -- so binding it to a guessed slug would be worse than
    binding it to none. Recovery is already designed for: ``cycle``'s OUTLINED
    and APPROVED branches re-run gate 0 / gate 1 as an idempotent re-approve
    precisely when a session holds no policy record. The cost is one extra
    approval card per in-flight slug, once.
    """
    if not isinstance(pin, dict):
        return Registry()
    return Registry(anchor=str(pin.get("session_id") or ""))


def load(registry_path: Path, pin_path: Path | None = None) -> Registry:
    """Read the registry, migrating from a v1 pin when there is no registry."""
    try:
        return from_payload(json.loads(registry_path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    if pin_path is not None:
        try:
            return migrate_from_pin(json.loads(pin_path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    return Registry()


def live_slugs(reg: Registry, statuses: dict[str, str], gate_counts: dict[str, int],
               *, is_blocked, in_flight: dict | None = None,
               in_flight_timeout_s: int = 900) -> list[str]:
    """Slugs currently occupying a concurrency slot.

    A slug holds its slot when ANY of these is true:

    * its session is mid-turn (``is_blocked``), or
    * it has a gate waiting, or
    * the console claimed it recently and the server has not caught up yet.

    **A slug parked on a gate keeps its slot, deliberately.** Parked is not
    done: the work is half-finished and starting a fourth slug would mean more
    articles in flight than the cap says. It also means answering a gate flips
    the slug from waiting to running with no slot churn.

    The third clause is what stops a just-dispatched slug being counted as free
    for the two seconds before its session reports ``running``, which would let
    one poll dispatch the cap twice over.

    ``is_blocked`` is injected rather than imported so this module stays free of
    ``state``; they must agree, which is why there is one function to pass in.
    """
    flight = in_flight or {}
    out = []
    for slug in reg.sessions:
        if is_blocked(str(statuses.get(slug) or "")):
            out.append(slug)
            continue
        if gate_counts.get(slug):
            out.append(slug)
            continue
        claim = flight.get(slug)
        if claim is not None and claim.age() < in_flight_timeout_s:
            out.append(slug)
    return out


def finished_slugs(reg: Registry, statuses: dict[str, str],
                   gate_counts: dict[str, int], *, is_blocked,
                   terminal_backlog: dict[str, bool] | None = None) -> list[str]:
    """Slugs whose slot can be released because the article is PUBLISHED.

    Idle with no gate is necessary but not sufficient: a session goes idle
    between turns, and at every gate the human has not answered yet. So the
    backlog status is the authority on "done" -- ``terminal_backlog[slug]`` is
    True when the entry reached ``PUBLISHED``.

    Without the backlog check a slug would free its slot the moment its first
    turn ended, and the scheduler would start a fourth slug while three were
    still mid-article.

    See :func:`failed_slugs` for the other way a slot comes free.
    """
    done = terminal_backlog or {}
    return [
        slug for slug in reg.sessions
        if not is_blocked(str(statuses.get(slug) or ""))
        and not gate_counts.get(slug)
        and done.get(slug, False)
    ]


def failed_slugs(reg: Registry, statuses: dict[str, str]) -> list[str]:
    """Slugs whose session died. Their slots must come free too.

    Found the hard way: three sessions failed at startup (a stale agent spec
    passed an argument the policy no longer took), and because ``PUBLISHED``
    never arrived, :func:`finished_slugs` kept all three slots occupied
    forever. The queue could not advance and the console offered no way out
    except deleting the registry by hand.

    A dead session is not the same as a finished one, so these do NOT go
    quietly: the caller records them in ``failed`` so the slug stays visible
    and has to be retried deliberately rather than silently restarted.
    """
    return [slug for slug in reg.sessions
            if str(statuses.get(slug) or "") == "failed"]


def admit(reg: Registry, *, free_slots: int, shipped_today: int,
          max_articles_per_day: int, cap: int = 0) -> tuple[list[str], str]:
    """Which queued slugs may start now, and why no more than that.

    Two independent limits, and the reason string names whichever bit:

    * ``free_slots`` -- the concurrency cap. How many run at once.
    * ``max_articles_per_day`` -- the article ceiling, counted from shipping
      receipts on disk. How many ship in a UTC day.

    These are different numbers counting different things, and the message has
    to say which one stopped the dispatch or the operator will read "3" as a
    daily limit. The article ceiling moved here from ``publish_gate``'s R3,
    which could not survive fan-out: its record is per-session state, so N
    sessions each counted only their own article.
    """
    if not reg.queue:
        return [], ""
    remaining_articles = max_articles_per_day - shipped_today
    if remaining_articles <= 0:
        return [], (
            f"Article ceiling reached: {shipped_today} of "
            f"{max_articles_per_day} distinct articles already shipped today "
            f"(UTC). Queued slugs stay queued until tomorrow."
        )
    if free_slots <= 0:
        # ``cap`` is passed in rather than derived: free_slots is cap minus
        # LIVE slugs, and live is not len(sessions) -- a session can sit in the
        # registry having already released its slot. Computing the cap from
        # those two would print a number that is simply wrong.
        limit = f"cap {cap} concurrent" if cap else "all slots busy"
        return [], (
            f"No free slot ({limit}). {len(reg.queue)} slug(s) queued."
        )
    allowed = min(free_slots, remaining_articles, len(reg.queue))
    note = ""
    if allowed < len(reg.queue) and allowed == remaining_articles < free_slots:
        note = (
            f"Only {remaining_articles} article(s) left under today's ceiling "
            f"of {max_articles_per_day}, so fewer slugs start than slots allow."
        )
    return list(reg.queue[:allowed]), note


def save(registry_path: Path, reg: Registry, *, server_url: str = "",
         agent: str = "") -> bool:
    """Write atomically. Returns False rather than raising on an I/O failure.

    Temp file plus ``os.replace`` because two browser tabs share one process and
    a ``factory restart-ui`` can overlap a stale tab's final write: a torn file
    would be read back as "no cache" on the next load, silently dropping the
    queue. ``os.replace`` is atomic on the same filesystem.
    """
    try:
        registry_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = registry_path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(to_payload(reg, server_url=server_url, agent=agent), indent=2)
            + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, registry_path)
        return True
    except OSError:
        return False
