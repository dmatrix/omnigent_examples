"""Process-wide console runtime: client, session identity, in-flight cycle.

Streamlit re-executes the script top to bottom on every interaction, so nothing
here may live in ``st.session_state`` -- that is per browser tab. Session
identity in particular is *factory* state, not browser state: two tabs each
creating their own session would split ``_publish_gate_approved_slugs``, so one
tab's gate-1 approval would make the other tab's ``post_social`` DENY. That is
the worst failure mode this console can have, and holding one runtime per
process is what prevents it.

The runtime is cached with ``st.cache_resource`` by the app. This module itself
imports no Streamlit, so it stays testable and reusable from the headless smoke
script.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import registry as registry_mod
from omni import Omni, OmniError

# The session status vocabulary, taken from Omnigent's own type:
#
#     Literal["idle", "launching", "running", "waiting", "failed"]
#
# This used to be tested as `status not in ("idle", "ready", "completed", "")`,
# an allowlist in which only "idle" is actually a session status -- "ready" and
# "completed" are turn statuses and never appear here. The consequence was that
# **"failed" counted as busy**: a session whose last turn died left Run Cycle
# disabled for good, with `status failed` the only clue. Listing the busy states
# positively instead means an unrecognised status degrades to "not working",
# which is the safe direction for both the button and the figure.

#: The supervisor is actively working.
BUSY_STATUSES = ("launching", "running")

#: Parked on an elicitation. Nothing is being computed, but a new cycle must
#: not start on top of it.
WAITING_STATUSES = ("waiting",)

#: Nothing in flight. ``""`` is here because a session that has never run
#: reports no status at all.
TERMINAL_STATUSES = ("idle", "failed", "")


def is_busy(status: str) -> bool:
    """Whether the supervisor is mid-turn.

    Shared so the Run Cycle button and the animated belt read one rule: a belt
    running at full pitch while Run Cycle is enabled would be telling the
    operator two different things about the same session.
    """
    return status in BUSY_STATUSES


def is_blocked(status: str) -> bool:
    """Whether a new cycle must not be started yet."""
    return status in BUSY_STATUSES or status in WAITING_STATUSES


def has_failed(status: str) -> bool:
    """Whether the last turn ended in failure.

    Terminal, not busy: the session is idle again and a new cycle may start.
    """
    return status == "failed"


@dataclass
class InFlight:
    """A cycle the console believes is running."""

    token: str
    started_at: float = field(default_factory=time.time)

    def age(self) -> float:
        return time.time() - self.started_at


class SessionLookupError(RuntimeError):
    """The console could not establish a session, with a reason worth showing."""


@dataclass
class Preflight:
    """The four checks the sidebar renders."""

    server: bool = False
    agent: bool = False
    host: bool = False
    session: bool = False
    detail: dict = field(default_factory=dict)

    @property
    def backend_ready(self) -> bool:
        return self.server and self.agent and self.host

    @property
    def all_ok(self) -> bool:
        return self.backend_ready and self.session


class ConsoleRuntime:
    """One per console process. Holds the client, the fleet, the lock.

    It used to hold *the* session id. It now holds a slug-to-session registry
    plus the concurrency slots, because several slugs can run at once. Still one
    per process, and for the same reason as before: two browser tabs must agree
    on which session owns which slug, and the slots are factory state rather
    than browser state.
    """

    def __init__(self, cfg) -> None:
        self.cfg = cfg
        self.omni = Omni(cfg.server_url, headers=cfg.auth_headers())
        self.lock = threading.Lock()
        self.registry = registry_mod.load(cfg.session_registry, cfg.session_cache)
        #: slug -> claim. Was one slot for the whole process, which meant a cycle
        #: on one slug blocked every other slug.
        self.in_flight: dict[str, InFlight] = {}
        self.server_started_at: float = 0.0
        self.last_error: str = ""
        self.archived_on_create: list[str] = []
        self.kept_on_create: list[str] = []
        #: Last reconciliation, so the Run control and the scheduler read one
        #: view rather than polling twice.
        self.statuses: dict[str, str] = {}
        self.gate_counts: dict[str, int] = {}
        self.last_admission_note: str = ""

    # -- one-session compatibility ----------------------------------------
    #
    # ``RT.session_id`` is read in ~17 places across app.py and smoke.py. Keeping
    # it as a property is what makes this migration incremental: a call site that
    # has not been converted yet keeps working instead of raising AttributeError
    # inside a 2s fragment, where there is no stack for the operator to see.
    @property
    def session_id(self) -> str:
        """The session a slug-less action should target.

        The anchor when there is one; otherwise the only slug's session, so a
        single-slug fleet behaves exactly as the single-session console did.
        Empty when several slugs are live, because then there is no "the"
        session and any caller still assuming one needs converting.
        """
        if self.registry.anchor:
            return self.registry.anchor
        ids = self.registry.session_ids()
        return ids[0] if len(ids) == 1 else ""

    @session_id.setter
    def session_id(self, value: str) -> None:
        self.registry.anchor = str(value or "")

    def anchor_session(self) -> str:
        return self.registry.anchor or self.session_id

    def live_session_ids(self) -> list[str]:
        """Every session the gate panel must poll, anchor included."""
        ids = self.registry.session_ids()
        anchor = self.registry.anchor
        if anchor and anchor not in ids:
            ids.append(anchor)
        return ids

    def save_registry(self) -> None:
        registry_mod.save(self.cfg.session_registry, self.registry,
                          server_url=self.cfg.server_url, agent=self.cfg.agent_name)

    # -- preflight --------------------------------------------------------
    def preflight(self) -> Preflight:
        """Cheap health probe. Never raises; the UI renders whatever it finds."""
        state = Preflight()
        if not self.omni.ping():
            return state
        state.server = True
        try:
            agent = self.omni.resolve_agent(self.cfg.agent_name)
            state.agent = agent is not None
            if agent:
                state.detail["agent_id"] = agent.id
                state.detail["harness"] = agent.harness
            hosts = self.omni.list_launch_hosts()
            state.host = bool(hosts)
            if hosts:
                state.detail["host_id"] = hosts[0].host_id
                state.detail["host_label"] = hosts[0].label
        except OmniError as exc:
            self.last_error = str(exc)
            return state
        state.session = bool(self.session_id) or bool(self.find_session())
        if state.session:
            state.detail["session_id"] = self.session_id
        return state

    # -- session identity -------------------------------------------------
    def find_session(self) -> str:
        """Reattach to this console's session, without creating one.

        The durable, server-side **label** is authoritative; ``session.json`` is
        only a cache to save a list call. Making the label the source of truth
        is also what lets a hosted deployment keep no storage at all.
        """
        if self.session_id:
            return self.session_id

        cached = self._cached_session_id()
        if cached:
            try:
                snapshot = self.omni.get(cached)
            except OmniError:
                snapshot = {}
            # Existence is not enough: an archived session still resolves, and
            # taking it here bypassed the label search entirely. That is how a
            # session archived minutes earlier was handed back as "the" session
            # after a restart, while the label search would have picked the
            # right one.
            exists = bool(snapshot.get("session_id") or snapshot.get("id"))
            if exists and not snapshot.get("archived"):
                self.session_id = cached
                return cached
            # Stale cache: fall through to the label search rather than
            # creating a new session, which would silently orphan gate memory.

        try:
            sessions = self.omni.list_sessions(limit=50, agent_name=self.cfg.agent_name)
        except OmniError as exc:
            self.last_error = str(exc)
            return ""
        matches = self._labelled(sessions)
        if not matches:
            return ""
        # Newest wins, and deliberately so. This used to take whichever row the
        # server happened to return first, with no ordering guarantee. Once more
        # than one session carried the label -- which "Start a fresh session"
        # produced every time it ran -- the console and `factory status` could
        # attach to DIFFERENT sessions, and a restart could silently drop back
        # to a dead one. Hours were spent diagnosing an idle session while the
        # browser drove a live one.
        newest = matches[0]
        self.session_id = str(newest.get("session_id") or newest.get("id") or "")
        if self.session_id:
            self._write_session_cache(self.session_id)
        return self.session_id

    def _labelled(self, sessions: list[dict], slug: str | None = None) -> list[dict]:
        """Unarchived sessions carrying this console's label, newest first.

        :param slug: When given, keep only sessions carrying that ``slug``
            label. ``""`` selects the slug-LESS sessions -- the anchor and any
            pre-fan-out session -- which is how migration tells old from new.
        """
        key, value = self.cfg.session_label_key, self.cfg.agent_name
        matches = []
        for row in sessions:
            labels = row.get("labels") or {}
            if not isinstance(labels, dict) or labels.get(key) != value:
                continue
            if row.get("archived"):
                continue
            if not (row.get("session_id") or row.get("id")):
                continue
            if slug is not None and str(labels.get("slug") or "") != slug:
                continue
            matches.append(row)
        matches.sort(key=lambda r: r.get("created_at") or 0, reverse=True)
        return matches

    def session_for(self, slug: str, *, create: bool = False,
                    sessions: list[dict] | None = None) -> str:
        """The session that owns ``slug``, optionally creating it.

        Resolution order mirrors ``find_session``: the registry first, then the
        server's ``slug`` label, then optionally create. The label is
        authoritative -- the registry file is a cache that ``reconcile`` can
        rebuild -- so a lost file never strands a running slug.

        :param sessions: Pre-fetched ``list_sessions`` rows. The label search is
            worth doing (it recovers a slug whose registry entry was lost) but
            not once per slug: dispatching three slugs did three list calls
            until the scheduler started passing one result in.
        """
        if not slug:
            return self.anchor_session()
        known = self.registry.session_for(slug)
        if known:
            try:
                snapshot = self.omni.get(known)
            except OmniError:
                snapshot = {}
            # Existence alone is not enough: an archived session still resolves.
            # Same trap find_session documents, one level down.
            exists = bool(snapshot.get("session_id") or snapshot.get("id"))
            if exists and not snapshot.get("archived"):
                return known
            self.registry.release(slug)

        if sessions is None:
            try:
                sessions = self.omni.list_sessions(
                    limit=50, agent_name=self.cfg.agent_name)
            except OmniError as exc:
                self.last_error = str(exc)
                return ""
        matches = self._labelled(sessions, slug=slug)
        if matches:
            sid = str(matches[0].get("session_id") or matches[0].get("id") or "")
            if sid:
                with self.lock:
                    self.registry.assign(slug, sid)
                self.save_registry()
                return sid
        return self.create_session(slug) if create else ""

    def rival_sessions(self) -> list[dict]:
        """Other unarchived sessions competing for this console's label.

        Surfaced in the UI because it is the one piece of state that makes the
        console and the CLI disagree about which session is "the" session.
        """
        try:
            sessions = self.omni.list_sessions(limit=50, agent_name=self.cfg.agent_name)
        except OmniError:
            return []
        return [row for row in self._labelled(sessions)
                if str(row.get("session_id") or row.get("id")) != self.session_id]

    def create_session(self, slug: str = "") -> str:
        """Create a session, for one slug or slug-less as the anchor.

        Explicit for the anchor, automatic for a slug: ``session_for(slug,
        create=True)`` is how the scheduler starts work, and a brand-new slug
        has no prior approvals to discard. The caution below applies to the
        slug-LESS case, where a replacement really would strand gate memory.

        Auto-creating on a missing session would quietly discard the approved
        slugs a prior session had earned, and the next ``post_social`` would be
        DENIED with no visible reason. The UI asks first.
        """
        agent = self.omni.resolve_agent(self.cfg.agent_name)
        if agent is None:
            raise SessionLookupError(
                f"agent {self.cfg.agent_name!r} is not registered on {self.cfg.server_url}. "
                "The server was started without --agent."
            )
        hosts = self.omni.list_launch_hosts()
        if not hosts:
            raise SessionLookupError(
                "no online host can launch a runner. Start one with: "
                f"omnigent host --background --server {self.cfg.server_url}"
            )
        session_id = self.omni.create_from_agent_id(
            agent.id,
            # The runner is spawned with cwd=workspace, and the factory's tools
            # resolve their paths from the process cwd, so this must be the repo
            # root -- not the agent directory.
            workspace=str(self.cfg.repo_root),
            host_id=hosts[0].host_id,
            title=f"content_factory console · {slug}" if slug else "content_factory console",
            labels=self.cfg.labels_for(slug),
        )
        if slug:
            # Deliberately NO retirement here. Creating a slug's session is
            # routine -- the scheduler does it up to `max_parallel` times -- and
            # retiring on each one would archive the siblings running beside it.
            # Finished sessions are cleaned up by an explicit operator action
            # instead.
            with self.lock:
                self.registry.assign(slug, session_id)
            self.save_registry()
            return session_id

        # The slug-less anchor still replaces its predecessor. Leaving a pile of
        # labelled sessions behind is what made the console and the CLI point at
        # different ones. Everything in the registry is spared, as is anything
        # with a gate open or still running.
        self.archived_on_create, self.kept_on_create = self._retire_previous(
            {session_id, *self.registry.session_ids()}
        )
        self.session_id = session_id
        self.save_registry()
        return session_id

    def _retire_previous(self, keep: str | set[str]) -> tuple[list[str], list[str]]:
        """Archive labelled sessions that are genuinely finished.

        Returns ``(archived, kept)``.

        Three reasons to spare a row, and the third was missing:

        * it is one we were told to keep;
        * it has a gate open -- that belongs to the operator to answer rather
          than to us to hide;
        * **it is still running.** ``pending_elicitations_count`` is 0 for a
          session that is mid-turn but has not raised a gate yet, so the first
          two rules alone archived live work. Pressing "Start a fresh session"
          in a second tab did exactly that. ``is_blocked`` is the same rule the
          Run button uses, so the console cannot hold two opinions about what
          "busy" means.
        """
        archived: list[str] = []
        kept: list[str] = []
        keeping = {keep} if isinstance(keep, str) else set(keep)
        try:
            sessions = self.omni.list_sessions(limit=50, agent_name=self.cfg.agent_name)
        except OmniError:
            return archived, kept
        for row in self._labelled(sessions):
            sid = str(row.get("session_id") or row.get("id"))
            if sid in keeping:
                continue
            if row.get("pending_elicitations_count"):
                kept.append(sid)
                continue
            if is_blocked(str(row.get("status") or "")):
                kept.append(sid)
                continue
            try:
                self.omni.archive_session(sid)
                archived.append(sid)
            except OmniError:
                kept.append(sid)
        return archived, kept

    def _cached_session_id(self) -> str:
        try:
            payload = json.loads(self.cfg.session_cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        value = payload.get("session_id") if isinstance(payload, dict) else None
        return str(value) if value else ""

    def _write_session_cache(self, session_id: str) -> None:
        try:
            self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
            self.cfg.session_cache.write_text(
                json.dumps(
                    {
                        "session_id": session_id,
                        "server_url": self.cfg.server_url,
                        "agent": self.cfg.agent_name,
                        "created_at": time.time(),
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        except OSError:
            # A cache we cannot write is not an error: the label is authoritative.
            pass

    # -- running a cycle --------------------------------------------------
    def can_start(self, pending_gates: int, status: str, slug: str = "") -> bool:
        """Whether Run Cycle should be enabled for ``slug``.

        Three guards, of which this is the first: no run while a gate is open or
        a turn is active. The second is the token held under the lock; the third
        is the token echoed into the message, so a duplicate that slips past
        both is at least *visible* in the transcript rather than silently
        running two cycles against one backlog slug.

        ``pending_gates`` must be the count for THIS slug, not the fleet. It
        used to be the whole session's elicitation count, which also includes
        the ``user_daily_cost_budget`` ASKs at $30/$60/$90/$120 and the
        turn-one scheduled-task ASK -- so a single cost card disabled Run for
        the entire factory, and under fan-out would deadlock every slug on one
        budget prompt.
        """
        if pending_gates:
            return False
        # Only the statuses that genuinely mean "do not start" block here. A
        # status this console does not recognise falls through to the in-flight
        # token below, which is the real double-run guard anyway -- far better
        # than a vocabulary drift silently bricking the button.
        if is_blocked(status):
            return False
        return not self.claimed(slug)

    def claimed(self, slug: str = "") -> bool:
        """Whether this slug's claim is still live."""
        flight = self.in_flight.get(slug)
        return bool(flight and flight.age() < self.cfg.in_flight_timeout_s)

    def claim_cycle(self, slug: str = "") -> str | None:
        """Take one slug's in-flight slot. A token, or None if already held.

        Per slug, not per process. One shared slot meant a cycle on slug A
        disabled Run for every other slug, which is the opposite of what
        fan-out needs.
        """
        with self.lock:
            flight = self.in_flight.get(slug)
            if flight and flight.age() < self.cfg.in_flight_timeout_s:
                return None
            token = f"{int(time.time())}-{os.getpid()}-{slug or 'anchor'}"
            self.in_flight[slug] = InFlight(token=token)
            return token

    def release_cycle(self, slug: str = "") -> None:
        with self.lock:
            self.in_flight.pop(slug, None)

    # -- the scheduler ----------------------------------------------------
    def reconcile(self, statuses: dict[str, str], gate_counts: dict[str, int],
                  terminal_backlog: dict[str, bool]) -> list[str]:
        """Free the slots of slugs that are genuinely done. Returns their names.

        Replaces the single-slot release the main script used to do. Finishing
        needs the BACKLOG to say ``PUBLISHED``, not just an idle session: a
        session goes idle between every turn and at every unanswered gate, so
        releasing on idle alone would start a fourth slug while three were still
        mid-article.
        """
        self.statuses = dict(statuses)
        self.gate_counts = dict(gate_counts)
        done = registry_mod.finished_slugs(
            self.registry, statuses, gate_counts,
            is_blocked=is_blocked, terminal_backlog=terminal_backlog)
        # A dead session frees its slot too, but loudly. Without this a failed
        # slug held its slot forever -- PUBLISHED never arrives for it -- and
        # the queue stalled with no way out but editing the registry by hand.
        broken = registry_mod.failed_slugs(self.registry, statuses)
        if not done and not broken:
            return []
        with self.lock:
            for slug in done:
                self.registry.release(slug)
                self.in_flight.pop(slug, None)
            for slug in broken:
                sid = self.registry.session_for(slug)
                self.registry.release(slug)
                self.in_flight.pop(slug, None)
                # Recorded, not requeued: a session that died needs a human to
                # look at why before it runs again.
                self.registry.failed[slug] = (
                    f"session {sid[:12]} ended in status 'failed' -- see its "
                    f"transcript or the runner log"
                )
        self.save_registry()
        return done + broken

    def refresh_fleet(self) -> None:
        """Update ``statuses`` and ``gate_counts`` for every registry slug.

        One ``list_sessions`` call, because that route carries ``status`` and
        ``pending_elicitations_count`` per row -- N snapshot GETs would buy
        nothing here. Never raises: a status line is not worth failing a render
        over, and a stale view degrades to the previous one.
        """
        try:
            rows = self.omni.list_sessions(limit=50, agent_name=self.cfg.agent_name)
        except OmniError:
            return
        by_id = {str(r.get("session_id") or r.get("id")): r for r in rows}
        statuses, counts = {}, {}
        for slug, entry in self.registry.sessions.items():
            row = by_id.get(entry.session_id) or {}
            statuses[slug] = str(row.get("status") or "")
            counts[slug] = int(row.get("pending_elicitations_count") or 0)
        self.statuses = statuses
        self.gate_counts = counts

    def free_slots(self) -> int:
        live = registry_mod.live_slugs(
            self.registry, self.statuses, self.gate_counts,
            is_blocked=is_blocked, in_flight=self.in_flight,
            in_flight_timeout_s=self.cfg.in_flight_timeout_s)
        return max(0, self.cfg.max_parallel - len(live))

    def pump(self, message_for, *, shipped_today: int) -> list[str]:
        """Start as many queued slugs as the two caps allow. Returns the started.

        :param message_for: ``(slug, token) -> str``, the instruction to send.
            Injected so this never imports ``cycle`` and stays unit-testable.
            The token is the claim this pump just took, so it lands in the
            transcript and a duplicate dispatch is visible there.
        :param shipped_today: Distinct articles already shipped this UTC day,
            counted from disk receipts. The relocated article ceiling.

        It makes **no reads of its own** -- statuses and gate counts come from
        the reconciliation the gate panel already performed. That is what keeps
        a 2s tick cheap enough to also be the scheduler.

        Lock discipline: slots are chosen and recorded under the lock, but the
        HTTP calls happen outside it. Holding a lock across a 10s httpx timeout
        would freeze every browser tab's fragment.
        """
        with self.lock:
            allowed, note = registry_mod.admit(
                self.registry,
                free_slots=self.free_slots(),
                shipped_today=shipped_today,
                max_articles_per_day=self.cfg.max_articles_per_day,
                cap=self.cfg.max_parallel,
            )
            self.last_admission_note = note

        # One list call for the whole dispatch, not one per slug. The label
        # search inside session_for is worth keeping -- it recovers a slug whose
        # registry entry was lost -- but N of them per tick is not. An empty
        # list is a safe fallback: session_for then just creates.
        rows: list[dict] = []
        if allowed:
            try:
                rows = self.omni.list_sessions(
                    limit=50, agent_name=self.cfg.agent_name)
            except OmniError:
                rows = []

        started: list[str] = []
        for slug in allowed:
            token = self.claim_cycle(slug)
            if token is None:
                # Another tab's pump got here first on this same tick. Not an
                # error: per-slug claims exist precisely so this is a no-op.
                continue
            try:
                sid = self.session_for(slug, create=True, sessions=rows)
                if not sid:
                    raise OmniError(f"no session could be created for {slug!r}")
                self.omni.send_message(sid, message_for(slug, token))
            except (OmniError, SessionLookupError) as exc:
                self.release_cycle(slug)
                with self.lock:
                    gave_up = self.registry.record_failure(slug, str(exc))
                self.save_registry()
                self.last_error = str(exc)
                if gave_up:
                    continue
                # Leave it at the head of the queue: a transient failure should
                # cost a retry, not its place in line.
                break
            with self.lock:
                self.registry.queue = [s for s in self.registry.queue if s != slug]
            started.append(slug)

        if started:
            self.save_registry()
        return started

    def enqueue(self, slugs) -> list[str]:
        with self.lock:
            added = self.registry.enqueue(slugs)
        if added:
            self.save_registry()
        return added

    # -- backend lifecycle, via the launcher ------------------------------
    def start_backend(self, timeout: int = 90) -> tuple[bool, str]:
        """Run ``factory up --backend-only``.

        The single place the console spawns anything, and the exception is
        deliberate: a button press is user-initiated and single-flight (the
        launcher takes its own lock), unlike a spawn in the Streamlit script
        body, which would fire again on every rerun and in every browser tab.
        Hosted deployments set ``allow_backend_start=False`` and never show the
        button.
        """
        if not self.cfg.allow_backend_start:
            return False, "starting the backend is disabled in this deployment"
        launcher = self.cfg.launcher
        if not launcher.is_file():
            return False, f"launcher not found at {launcher}"
        try:
            completed = subprocess.run(
                [str(launcher), "up", "--backend-only"],
                cwd=str(self.cfg.repo_root),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return False, f"factory up did not finish within {timeout}s"
        except OSError as exc:
            return False, f"could not run {launcher}: {exc}"
        output = (completed.stdout or "") + (completed.stderr or "")
        return completed.returncode == 0, output.strip()


def interrupted_gate(cfg) -> dict | None:
    """The receipt left behind when the backend stopped with a gate open.

    Deliberately *not* a restored gate card. The parked awaiter died with the
    process, so a restored card's Approve would complete a Future that no longer
    exists -- the "phantom pending row" the framework's in-memory index is
    designed to make impossible. This is a note about what happened, with a
    resume action, and the real gate is re-raised by the policy when the cycle
    is retried.
    """
    try:
        payload = json.loads(cfg.interrupted_gate_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


# ── declined-gate receipts ─────────────────────────────────────────────────
#
# Declining gate 1 is not the end of a draft's life -- it is the start of a
# hand-edit. The supervisor leaves the entry at DRAFTED and stops, and
# ``publish_gate`` deliberately leaves its approved-slug record untouched, so
# **nothing anywhere remembers that the decline happened**. Without a receipt
# the human has to recall which slug they rejected and find it again in the Run
# menu; worse, there is no way to tell an edited draft from an untouched one.
#
# Same shape as the interrupted-gate receipt above: a note about what happened
# plus a resume action, never a restored card. The parked awaiter is gone the
# moment the decline is answered, and the real gate is re-raised by the policy
# when the cycle is retried.


def _draft_stat(path) -> dict:
    """``mtime_ns``/``size`` of a draft, for detecting a later edit.

    Both, not just mtime: an editor that preserves mtime is unusual but a size
    change is unmistakable, and the pair costs nothing.
    """
    try:
        stat = Path(path).stat()
    except (OSError, TypeError):
        return {}
    return {"mtime_ns": stat.st_mtime_ns, "size": stat.st_size}


def record_decline(cfg, slug: str, gate: str, reason: str, draft_path=None) -> None:
    """Remember that the human declined ``gate`` for ``slug``.

    :param reason: The human's own words, verbatim. Quoted back into the resume
        instruction so the editor is told why it was rejected.
    :param draft_path: The draft on disk, stat'd now so a later edit is
        detectable.
    """
    if not slug:
        return
    receipts = declined_gates(cfg)
    receipts[slug] = {
        "slug": slug,
        "gate": gate,
        "declined_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reason": (reason or "").strip(),
        "draft_path": str(draft_path) if draft_path else "",
        "draft_at_decline": _draft_stat(draft_path) if draft_path else {},
    }
    try:
        cfg.declined_gates_file.parent.mkdir(parents=True, exist_ok=True)
        cfg.declined_gates_file.write_text(
            json.dumps(receipts, indent=2), encoding="utf-8")
    except OSError:
        # A receipt we cannot write is a lost convenience, not a lost decline --
        # the decline itself already went to the server.
        pass


def declined_gates(cfg) -> dict:
    """All outstanding decline receipts, keyed by slug."""
    try:
        payload = json.loads(cfg.declined_gates_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def clear_decline(cfg, slug: str, gate: str = "") -> None:
    """Drop one slug's receipt -- on resume, or when the human dismisses it.

    :param gate: When given, clear the receipt only if it is for THAT gate.
        Receipts are keyed by slug alone, and one slug now has more than one
        gate that can be declined with a reason (gate 0 on the outline, gate 2b
        on the social copy). Without this check, handling a gate-2b decline
        would silently drop an outstanding gate-0 receipt for the same slug and
        the human's earlier reason with it. An empty *gate* keeps the original
        unconditional behaviour, which is what dismissal and resume want.

        Note the remaining limit of slug keying: a second decline on the same
        slug still *overwrites* the first receipt in :func:`record_decline`.
        That is tolerable because the cycle is sequential -- gate 0 is settled
        long before gate 2b is reachable -- and each receipt carries its own
        ``gate`` field, so nothing silently reads the wrong one.
    """
    receipts = declined_gates(cfg)
    existing = receipts.get(slug)
    if existing is None:
        return
    if gate and str((existing or {}).get("gate") or "") != gate:
        return
    receipts.pop(slug, None)
    try:
        cfg.declined_gates_file.write_text(
            json.dumps(receipts, indent=2), encoding="utf-8")
    except OSError:
        pass


def draft_changed_since_decline(receipt: dict) -> bool | None:
    """Has the draft been edited since it was declined?

    :returns: ``True``/``False``, or ``None`` when it cannot be determined --
        no path recorded, or the file is unreadable now. ``None`` matters: the
        console must say "cannot tell" rather than assert "unchanged", which
        would talk the human out of a resume they should make.
    """
    before = receipt.get("draft_at_decline") or {}
    path = receipt.get("draft_path")
    if not path or not before:
        return None
    now = _draft_stat(path)
    if not now:
        return None
    return (now.get("mtime_ns"), now.get("size")) != (
        before.get("mtime_ns"), before.get("size"))


def clear_interrupted_gate(cfg) -> None:
    try:
        cfg.interrupted_gate_file.unlink()
    except OSError:
        pass
