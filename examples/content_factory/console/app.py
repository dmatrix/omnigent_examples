"""The content factory operator console.

Run it through the launcher, which brings the backend up first:

    ./examples/content_factory/console/factory up

Four panels: preflight (sidebar), then Dashboard (from disk), Approval Gates
(from the server) and Run progress (from the server) -- each a bordered
container carrying its own refresh interval and provenance badge, so it is
always clear which panel reads files and which polls the API. One button.
Free-form chat stays in the terminal REPL -- this is a control panel, not a
chat window.

Three independent ``st.fragment`` blocks poll at their own intervals, so the
gate queue stays responsive without re-reading the transcript every two
seconds. Polling rather than SSE is deliberate: the event stream has no replay,
so a gate raised before the page subscribed would be invisible, and
``pending_elicitations`` in the session snapshot exists precisely to fix that.
"""

from __future__ import annotations

import sys
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

import streamlit as st

# Streamlit runs this as a script, so its directory is already sys.path[0] and
# the sibling modules import by plain name. The factory root is added for
# content_store, which lives at the bundle root (not in tools/python/, where
# every file is imported as a tool).
_HERE = Path(__file__).resolve().parent
_FACTORY = _HERE.parent
for _p in (str(_HERE), str(_FACTORY)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import belt  # noqa: E402
import config  # noqa: E402
import cycle as cycle_mod  # noqa: E402
import content_store as cs  # noqa: E402
import dashboard as dash  # noqa: E402
import gates as gates_mod  # noqa: E402
import progress as prog  # noqa: E402
import state as state_mod  # noqa: E402
from omni import OmniError  # noqa: E402

CFG = config.load()

st.set_page_config(page_title="Content Factory", page_icon="*", layout="wide")


@st.cache_resource
def get_runtime():
    """One runtime per process, shared across tabs.

    Not ``st.session_state``: that is per browser tab, and two tabs with two
    sessions would split the publish gate's approved-slug memory.
    """
    return state_mod.ConsoleRuntime(CFG)


RT = get_runtime()


# -- helpers ---------------------------------------------------------------
@contextmanager
def panel(title: str, badge: str = "", count: int | None = None):
    """One bordered panel: heading on the left, refresh badge on the right.

    The three panels poll on three different clocks, so each says which clock it
    is on and where its data comes from. That distinction is the console's whole
    shape -- the dashboard is disk and keeps working with the backend down,
    while gates and progress are server state and do not.

    Used *inside* each ``st.fragment`` rather than around it, so the heading
    refreshes with the body. A header drawn outside the fragment would freeze:
    "Approval Gates (1)" would still read (1) after the last gate was answered.

    :param count: Appended as ``(n)`` when not ``None``. Zero is rendered too --
        an explicit ``(0)`` is information, not noise.
    """
    with st.container(border=True):
        head, meta = st.columns([3, 1], vertical_alignment="bottom")
        label = title if count is None else f"{title} ({count})"
        head.markdown(f"##### {label}")
        if badge:
            meta.caption(badge)
        yield


def _mark(mark: str) -> str:
    return {prog.MARK_OK: ":green[ok]", prog.MARK_FAIL: ":red[fail]",
            prog.MARK_WAIT: ":orange[waiting]",
            prog.MARK_ERROR: ":red[error]"}.get(mark, "")


@st.cache_data(ttl=2, show_spinner=False)
def _dashboard_data(fingerprint: tuple) -> tuple[list[dict], dict]:
    """Dashboard rows, cached on a cheap disk fingerprint.

    The fingerprint (not the clock) is the cache key, so re-parsing only happens
    when something on disk actually changed.

    Returns plain picklable types: ``st.cache_data`` pickles what it stores, and
    a tuple carrying the ``Totals`` dataclass is rejected outright. The caller
    rebuilds the dataclass.
    """
    rows, totals = dash.build(cs, CFG.content_root, ceiling=CFG.max_articles_per_day)
    return rows, asdict(totals)


def _fingerprint() -> tuple:
    paths = [cs.backlog_path(CFG.content_root), cs.artifacts_root(CFG.content_root)]
    out = []
    for path in paths:
        try:
            stat = path.stat()
            out.append((str(path), stat.st_mtime_ns, stat.st_size))
        except OSError:
            out.append((str(path), 0, 0))
    return tuple(out)


# -- sidebar: preflight ----------------------------------------------------
def render_sidebar(pf) -> None:
    with st.sidebar:
        st.title("Content Factory")
        st.caption("operator console")

        st.markdown("**Preflight**")
        for label, ok, detail in (
            ("server", pf.server, CFG.server_url),
            ("agent", pf.agent, CFG.agent_name if pf.agent else "not registered"),
            ("host", pf.host, pf.detail.get("host_label") or ("online" if pf.host else "offline")),
            ("session", pf.session, (RT.session_id or "none yet")[:22]),
        ):
            # Literal Unicode, not a `:green_circle:` shortcode: st.markdown
            # renders only a small set of emoji shortcodes, plus Streamlit's own
            # `:color[text]` and `:material/icon:` syntax. An unrecognised
            # shortcode is passed through as plain text.
            st.markdown(f"{'🟢' if ok else '🔴'} **{label}** `{detail}`")

        if RT.last_error:
            st.caption(f":red[{RT.last_error[:160]}]")

        # The one state that makes the console and `factory status` disagree.
        # Both now take the newest labelled session, so this is no longer a
        # correctness problem -- but a pile of them means an older session may
        # still be running, holding gates nothing on this page will show.
        rivals = RT.rival_sessions()
        if rivals:
            st.warning(
                f"{len(rivals)} other session(s) still carry "
                f"`{CFG.session_label_key}={CFG.agent_name}`. This console uses the "
                "newest. Older ones may hold gates you cannot see here.",
                icon=":material/layers:",
            )
            with st.expander(f"Other labelled sessions ({len(rivals)})"):
                for row in rivals:
                    sid = str(row.get("session_id") or row.get("id"))
                    st.caption(
                        f"`{sid[:16]}` status `{row.get('status') or '?'}` "
                        f"gates {row.get('pending_elicitations_count') or 0}"
                    )
                    if st.button("Archive", key=f"arch-{sid}"):
                        try:
                            RT.omni.archive_session(sid)
                            st.rerun()
                        except OmniError as exc:
                            st.error(str(exc))

        st.markdown("**Content root**")
        st.caption(f"`{CFG.content_root}`")

        st.markdown("**Refresh**")
        st.caption(
            f"gates {CFG.gates_interval} / progress {CFG.progress_interval} "
            f"/ dashboard {CFG.dashboard_interval}"
        )

        if pf.all_ok:
            with st.expander("Session"):
                st.caption(f"label `{CFG.session_label_key}={CFG.agent_name}`")
                st.caption(f"workspace `{CFG.repo_root}`")
                if st.button("Start a fresh session", use_container_width=True,
                             help="Clears gate memory: approved slugs and the daily "
                                  "ceiling start over. The old transcript is kept."):
                    st.session_state["confirm_fresh"] = True
            if st.session_state.get("confirm_fresh"):
                st.warning("This clears gate memory. Approvals already given stop counting.")
                col_a, col_b = st.columns(2)
                if col_a.button("Confirm", type="primary", use_container_width=True):
                    try:
                        RT.session_id = ""
                        RT.create_session()
                        if RT.archived_on_create:
                            st.toast(f"Archived {len(RT.archived_on_create)} old session(s)")
                        if RT.kept_on_create:
                            st.warning(
                                "Left "
                                + ", ".join(f"`{s[:12]}`" for s in RT.kept_on_create)
                                + " unarchived: a gate is still open on it. Answer or "
                                  "abandon that card, then archive it."
                            )
                        st.session_state["confirm_fresh"] = False
                        st.rerun()
                    except (state_mod.SessionLookupError, OmniError) as exc:
                        st.error(str(exc))
                if col_b.button("Cancel", use_container_width=True):
                    st.session_state["confirm_fresh"] = False
                    st.rerun()

        st.markdown("**Logs**")
        st.caption(f"`{CFG.state_dir / 'logs'}`")


# -- cold start ------------------------------------------------------------
def render_cold_start(pf) -> None:
    """What you see when the console is up but the backend is not.

    The dashboard still renders below this, because it reads disk rather than
    the API. Only gates and progress need the server.
    """
    st.subheader("Start the factory backend")
    st.write(
        "The console is running, but no Omnigent server is up yet. Starting it "
        "takes a few seconds and happens once per working session."
    )
    st.markdown(
        f"""
1. `omnigent server --agent examples/content_factory/` &mdash; pre-registers the
   custom `publish_gate` policy
2. `omnigent host --server {CFG.server_url}` &mdash; the runner that executes the
   tools, with cwd set to the repo root
3. session reattached by label `{CFG.session_label_key}={CFG.agent_name}`, so
   gate memory survives
"""
    )
    if CFG.allow_backend_start:
        if st.button("Start backend", type="primary"):
            with st.status("Starting the factory backend...", expanded=True) as status:
                ok, output = RT.start_backend()
                if output:
                    st.code(output[-2500:], language="text")
                if ok:
                    status.update(label="Backend up", state="complete")
                    st.cache_data.clear()
                    st.rerun()
                else:
                    status.update(label="Backend failed to start", state="error")
    else:
        st.info("This deployment does not start the backend from the UI.")
    st.code(f"{CFG.launcher} up", language="bash")


# -- the interrupted-gate receipt -----------------------------------------
def render_interrupted_gate() -> None:
    receipt = state_mod.interrupted_gate(CFG)
    if not receipt:
        return
    slug = receipt.get("slug") or "?"
    gate = receipt.get("gate") or "A gate"
    stopped = receipt.get("stopped_at") or "an earlier run"
    st.info(
        f"**{gate}** for `{slug}` was open when the backend stopped ({stopped}). "
        "It was **not** approved, and nothing was written. Resuming re-attempts the "
        "step, and the policy raises a fresh approval.",
        icon=":material/info:",
    )
    col_a, col_b = st.columns([1, 6])
    if col_a.button("Resume cycle", type="primary", key="resume_interrupted"):
        try:
            RT.omni.send_message(
                RT.session_id,
                f"Continue the interrupted cycle for `{slug}`. Re-read state from disk first.",
            )
            state_mod.clear_interrupted_gate(CFG)
            st.rerun()
        except OmniError as exc:
            st.error(str(exc))
    if col_b.button("Dismiss", key="dismiss_interrupted"):
        state_mod.clear_interrupted_gate(CFG)
        st.rerun()


def _render_declined_social(slug: str, receipt: dict) -> None:
    """A rejected social-copy review that still needs its revision sent.

    Normally the reject button sends the revision note immediately, so this
    only appears when that send failed or the turn died first. It is a retry,
    not a second decision: the gate itself was already answered.
    """
    changed = state_mod.draft_changed_since_decline(receipt)
    with st.container(border=True):
        st.markdown(f"**{cycle_mod.SOCIAL_GATE} rejected** / `{slug}`")
        if receipt.get("reason"):
            st.caption(f"Your reason: _{receipt['reason']}_")
        st.warning(
            "The rejection was recorded but the revision instructions were not "
            "sent, so `social_writer` has not been asked to revise anything yet.",
            icon=":material/sync_problem:",
        )
        if changed is True:
            st.caption(
                ":green[The staged copy has changed since you rejected it, so this "
                "will tell the supervisor to keep your edits and not re-generate.]"
            )
        col_a, col_b, _ = st.columns([2, 1, 4])
        if col_a.button("Send revision to social_writer", type="primary",
                        key=f"social-revise-{slug}"):
            try:
                RT.omni.send_message(RT.session_id, cycle_mod.social_revision_message(
                    slug, str(receipt.get("reason") or ""),
                    edited=changed is True,
                ))
                state_mod.clear_decline(CFG, slug)
                st.toast(f"Sent revision instructions for {slug}")
            except OmniError as exc:
                st.error(f"Could not send: {exc}")
            st.rerun()
        if col_b.button("Dismiss", key=f"social-dismiss-{slug}"):
            state_mod.clear_decline(CFG, slug)
            st.rerun()


def render_declined_drafts() -> None:
    """Rejected drafts waiting on a hand-edit, with a resume action.

    Declining gate 1 leaves the entry at DRAFTED and stops the cycle, and
    nothing on the server or on disk records that it happened -- ``publish_gate``
    deliberately leaves its approved-slug record untouched. So this is the only
    place the sequence "I rejected it / I edited it / run it again" is joined up.
    """
    receipts = state_mod.declined_gates(CFG)
    if not receipts:
        return
    rows, totals = _dashboard_data(_fingerprint())
    targets = cycle_mod.plan(rows, _gate1_approved(RT.session_id),
                             _gate0_approved(RT.session_id))
    runnable = {t.slug: t for t in targets}

    for slug, receipt in list(receipts.items()):
        gate = receipt.get("gate") or "A gate"
        if gate == cycle_mod.SOCIAL_GATE:
            _render_declined_social(slug, receipt)
            continue
        with st.container(border=True):
            changed = state_mod.draft_changed_since_decline(receipt)
            st.markdown(f"**{gate} rejected** / `{slug}`")
            if receipt.get("reason"):
                st.caption(f"Your reason: _{receipt['reason']}_")
            when = receipt.get("declined_at") or "earlier"
            if changed is True:
                st.success(
                    f"The draft has been edited since you rejected it ({when}). "
                    "Resuming sends **your** version to the editor; `blog_writer` "
                    "will not be allowed to rewrite it.",
                    icon=":material/edit_document:",
                )
            elif changed is False:
                st.warning(
                    f"The draft looks unchanged since you rejected it ({when}). "
                    "The editor will most likely reach the same verdict — edit "
                    f"`{receipt.get('draft_path') or 'the draft'}` first.",
                    icon=":material/info:",
                )
            else:
                # Never assert "unchanged" when the file cannot be stat'd: that
                # would argue the human out of a resume they should make.
                st.info(
                    f"Rejected {when}. The console cannot tell whether the draft "
                    "has changed, so resume when you are ready.",
                    icon=":material/info:",
                )
            if receipt.get("draft_path"):
                st.caption(f"`{receipt['draft_path']}`")

            target = runnable.get(slug)
            col_a, col_b, _ = st.columns([2, 1, 4])
            if target is None:
                st.caption(
                    f":orange[`{slug}` is no longer runnable — it may have been "
                    "published or removed from the backlog.]"
                )
            elif col_a.button("Resume review with my edits", type="primary",
                              key=f"resume-{slug}",
                              disabled=not RT.can_start(PENDING, STATUS)):
                token = RT.claim_cycle()
                if token is None:
                    st.warning("A cycle is already running.")
                else:
                    edit = cycle_mod.HumanEdit(
                        slug=slug,
                        declined_at=str(receipt.get("declined_at") or ""),
                        reason=str(receipt.get("reason") or ""),
                        changed=changed,
                    )
                    try:
                        RT.omni.send_message(RT.session_id, cycle_mod.message(
                            slug, targets, token,
                            ceiling=totals.get("ceiling"), human_edit=edit,
                        ))
                        state_mod.clear_decline(CFG, slug)
                        st.toast(f"Resuming editor review for {slug}")
                    except (OmniError, ValueError) as exc:
                        RT.release_cycle()
                        st.error(f"Could not resume: {exc}")
                st.rerun()
            if col_b.button("Dismiss", key=f"dismiss-decline-{slug}"):
                state_mod.clear_decline(CFG, slug)
                st.rerun()


# -- panels ---------------------------------------------------------------
def render_dashboard(running: bool = False) -> None:
    """The dashboard panel: headline numbers, the belt figure, then the table.

    :param running: Whether the supervisor is mid-turn. Only the belt uses it,
        and only to decide whether to move -- the numbers are the same either
        way. Defaults to ``False`` so the cold-start and no-session callers,
        where nothing *can* be running, get a frozen belt without having to say
        so.
    """
    rows, totals_dict = _dashboard_data(_fingerprint())
    totals = dash.Totals(**totals_dict)
    cols = st.columns(4)
    cols[0].metric("Published all-time", totals.published_all_time)
    cols[1].metric("Shipped today", totals.shipped_today, help="From disk receipts.")
    cols[2].metric(
        "Daily ceiling",
        totals.ceiling if totals.ceiling is not None else "-",
        help="The configured limit. The policy's live counter is session state "
             "and is not exposed over the API, so this is not a usage figure.",
    )
    cols[3].metric("Backlog READY", totals.ready)

    # The pipeline as a conveyor belt, between the headline numbers and the
    # per-slug detail: same data as the table below, read as flow rather than
    # as rows. Station counts are real; the motion means only "a cycle is
    # running", which `belt.caption` says out loud.
    counts = belt.counts_from_rows(rows)
    st.html(belt.belt_html(counts, running=running))
    st.caption(belt.caption(counts, running=running))

    if not rows:
        st.caption(f"No backlog entries found under `{CFG.content_root}`.")
        st.caption(f"UTC date {totals.utc_date} / read from disk, no server needed")
        return

    # Status pull-down, defaulting to unfinished work. The metrics and the belt
    # above stay unfiltered on purpose: "Published all-time" is a disk-derived
    # fact and PUBLISHED is a real station on the belt, so a filter reaching
    # either would have the station read 0 while the metric above it said 3.
    # Only the table narrows, and the caption below says by how much.
    present = dash.statuses_present(rows)
    picker, _spacer = st.columns([2, 3])
    chosen = picker.multiselect(
        "Status", present,
        default=[s for s in dash.default_statuses(rows) if s in present],
        key="dash_status_filter",
        help="Which backlog statuses to list. PUBLISHED is hidden by default: "
             "it is finished work, it only accumulates, and leaving it in made "
             "this table disagree with the Run menu, which never offers it.",
    )
    shown = dash.filter_rows(rows, chosen)

    if shown:
        st.dataframe(
            dash.styled_table(shown),
            hide_index=True,
            use_container_width=True,
            column_config={
                "slug": st.column_config.TextColumn("slug", width="medium"),
                "status": st.column_config.TextColumn("status", width="small"),
            },
        )
    elif chosen:
        st.caption(f"No entries with status {', '.join(f'`{c}`' for c in chosen)}.")
    else:
        st.caption("No status selected, so nothing is listed. Pick one above.")

    st.caption(
        f"{dash.hidden_note(rows, shown)} / UTC date {totals.utc_date} "
        "/ read from disk, no server needed"
    )


def _last_error():
    """The newest harness ``error`` item, or ``None``.

    Only called when the session status is ``failed``, so it costs one extra
    loopback GET in exactly the case where the operator needs the answer.
    """
    try:
        return prog.last_error(prog.rows_from_items(
            RT.omni.list_items(RT.session_id, limit=12)))
    except OmniError:
        return None


@st.cache_data(ttl=4, show_spinner=False)
def _gate0_approved(session_id: str) -> frozenset:
    """Slugs whose gate 0 already succeeded in this session.

    Same source and same reasoning as :func:`_gate1_approved`: the transcript
    is the event that made ``publish_gate`` write its approved-outline record,
    and no REST route exposes that record.
    """
    if not session_id:
        return frozenset()
    try:
        items = RT.omni.list_items(session_id, limit=300)
    except OmniError:
        return frozenset()
    return cycle_mod.gate0_approved_from_items(items)


@st.cache_data(ttl=4, show_spinner=False)
def _gate1_approved(session_id: str) -> frozenset:
    """Slugs whose gate 1 already succeeded in this session.

    Read from the transcript, which is the same event that made the policy
    write its approved-slug record. Scans deeper than the progress pane because
    gate 1 can be far behind the tail by the time the social step runs.
    """
    if not session_id:
        return frozenset()
    try:
        items = RT.omni.list_items(session_id, limit=300)
    except OmniError:
        return frozenset()
    return cycle_mod.gate1_approved_from_items(items)


def _running_now() -> bool:
    """Is ANY session mid-turn, as of this instant?

    The module-level ``STATUS`` is captured once per full script run, but the
    dashboard renders inside an ``st.fragment`` that polls on its own clock, so
    reusing it would freeze the belt for as long as the page sits still. One
    cheap loopback call per dashboard interval is the price of a belt that
    actually starts and stops with the cycle.

    **The fleet, not the anchor.** This asked only about ``RT.session_id``,
    which under fan-out is the slug-less anchor -- permanently idle, because it
    runs no slug. So the belt sat frozen while three slugs were mid-cycle, which
    is precisely the moment it exists to show.

    One ``list_sessions`` rather than N snapshot GETs: that route carries
    ``status`` per row, and the belt needs nothing else.
    """
    try:
        rows = RT.omni.list_sessions(limit=50, agent_name=CFG.agent_name)
    except OmniError:
        return False
    live = set(RT.registry.session_ids())
    anchor = RT.registry.anchor
    for row in rows:
        sid = str(row.get("session_id") or row.get("id"))
        if sid in live or (anchor and sid == anchor):
            if state_mod.is_busy(str(row.get("status") or "")):
                return True
    return False


def _artifact_summary(card) -> str:
    """The expander's title: what is inside, without having to open it.

    A missing artifact has to be visible while the row is still collapsed --
    otherwise the one case worth noticing is the one case you have to click to
    find.
    """
    if card.reviewed:
        if len(card.reviewed) == 1:
            doc = card.reviewed[0]
            label = f"{doc.label} · " if doc.label else ""
            return f"{label}{doc.path.name} · {len(doc.text):,} bytes, from disk"
        names = ", ".join(d.label or d.path.name for d in card.reviewed)
        total = sum(len(d.text) for d in card.reviewed)
        return f"{len(card.reviewed)} artifacts · {names} · {total:,} bytes"
    if card.slug and card.gate_label:
        return f"⚠ nothing on disk for {card.slug} yet"
    return "request details"


def _render_artifacts(card, editable: bool) -> None:
    """The documents a gate is about. Unchanged in substance, moved into a row.

    A social gate has two variants, and before this loop existed the card
    rendered only the first reviewed document -- and before that, always the
    blog draft, so a human approving social copy was shown text that was not
    the text being approved.

    Gate 2b is the only point a human reads the short-form copy, so it is
    editable in place: approving writes the box back to disk first, which makes
    "what was approved" and "what is on disk" the same bytes. Every other gate
    stays read-only -- a draft is edited in an editor, and an outline goes back
    to blog_writer with a reason.
    """
    if card.reviewed:
        for doc in card.reviewed:
            if len(card.reviewed) > 1:
                st.markdown(f"**{doc.label or doc.path.name}**")
            if editable:
                st.text_area(
                    "Edit before approving",
                    value=doc.text,
                    height=220,
                    key=_edit_key(card, doc),
                    label_visibility="collapsed",
                )
                st.caption("Edits here are written to disk when you approve.")
            else:
                st.markdown(doc.text)
    elif card.content_preview:
        st.code(card.content_preview[:800], language="json")
    if card.message:
        st.caption(card.message)
    if card.draft_path:
        st.caption(f"`{card.draft_path}`")


def render_gate_card(card) -> None:
    """One waiting gate as a single dense row.

    This used to be a tall block per card with the artifact expanded inline,
    which did not survive fan-out: three slugs waiting meant three screens of
    scrolling to find the one you wanted to answer. Now the row carries
    everything needed to *decide* -- which slug, which gate, how long it has
    waited -- and the artifact itself is one click away.
    """
    eid = card.elicitation_id
    editable = card.gate_label == cycle_mod.SOCIAL_GATE
    reject_key = f"rejecting-{eid}"

    with st.container(border=True):
        head, age, ok_col, no_col = st.columns(
            [5, 2, 1, 1], vertical_alignment="center")
        label = f"**{card.gate_label or card.title}**"
        if card.slug:
            label += f" &nbsp; `{card.slug}`"
        elif card.owner_slug:
            # A cost-budget or scheduled-task ASK carries no slug of its own.
            # Naming the session's slug is what tells three identical budget
            # cards apart.
            label += f" &nbsp; :gray[({card.owner_slug})]"
        head.markdown(label)
        age.caption(card.age_note())

        # Read both buttons BEFORE rendering the expander, act after. The old
        # code called st.stop() on a failed edit-save, which aborted every card
        # after this one and skipped the stale-blocked rerun check at the end of
        # the fragment -- so one bad write hid other slugs' gates entirely.
        approve = ok_col.button("Approve", type="primary", key=f"ok-{eid}",
                                use_container_width=True)
        reject = no_col.button("Reject", key=f"no-{eid}",
                               use_container_width=True)

        # Collapsed expanders still instantiate their children -- collapse is
        # client-side -- so the gate-2b textareas exist in session_state whether
        # or not this row is open, and _save_edits finds them either way. The
        # whole editable-row-behind-an-expander design rests on that.
        with st.expander(_artifact_summary(card), expanded=editable):
            _render_artifacts(card, editable)

        if approve:
            if editable and not _save_edits(card):
                # _save_edits has already shown the error. Fall through without
                # approving, and without stopping the script.
                pass
            else:
                _resolve(card, "accept")
        if reject:
            # Two-step, like the fresh-session confirm: the reason is the most
            # useful thing the human can leave behind, and once the gate is
            # resolved there is nowhere to put it.
            st.session_state[reject_key] = True

        if st.session_state.get(reject_key):
            reason = st.text_area(
                "Why? (optional — quoted to the editor when you resume)",
                key=f"reason-{card.elicitation_id}",
                placeholder="e.g. the lede buries the point; I'll rewrite it myself",
                height=80,
            )
            st.caption(
                f"Rejecting leaves `{card.slug or 'the entry'}` where it is and stops "
                "the cycle. Edit the draft on disk, then use **Resume review with my "
                "edits** above to send your version back through the editor."
                if card.slug else
                "Rejecting leaves this step undone and stops the cycle."
            )
            done, cancel, _ = st.columns([1, 1, 5])
            if done.button("Confirm reject", type="primary",
                           key=f"no-go-{card.elicitation_id}"):
                _resolve(card, "decline", reason=reason)
            if cancel.button("Cancel", key=f"no-cancel-{card.elicitation_id}"):
                st.session_state[reject_key] = False
                st.rerun()


def _resolve(card, action: str, reason: str = "") -> None:
    try:
        RT.omni.resolve_elicitation(card.session_id, card.elicitation_id, action)
    except OmniError as exc:
        st.error(f"Could not {action} this gate: {exc}")
        return
    if action == "accept":
        # An approval clears any earlier rejection of the same slug: the thing
        # the receipt existed to prompt has happened.
        if card.slug:
            state_mod.clear_decline(CFG, card.slug)
        # The gate-1 scan is cached; a fresh approval must be visible to the Run
        # menu immediately, or the next press re-raises the card just answered.
        st.cache_data.clear()
        st.toast(f"Approved {card.slug or card.tool}")
    else:
        # The server has the decline; the receipt is what lets the console
        # offer a resume afterwards. Nothing else records that this happened.
        if card.slug:
            state_mod.record_decline(
                CFG, card.slug, card.gate_label or "A gate", reason,
                draft_path=card.draft_path,
            )
        st.session_state[f"rejecting-{card.elicitation_id}"] = False

        # Gates 0 and 2b are revise loops, not dead ends. The denial alone does
        # not carry the human's words -- a declined elicitation's content is not
        # reliably surfaced to the agent -- so the reason goes as a message,
        # the same way gate 1's resume does it. Each gate routes to a DIFFERENT
        # agent: gate 0's reason goes to blog_writer, gate 2b's to social_writer,
        # and sending one to the wrong agent would have it rewrite the wrong
        # artifact.
        _revision = {
            cycle_mod.SOCIAL_GATE: cycle_mod.social_revision_message,
            cycle_mod.OUTLINE_GATE: cycle_mod.outline_revision_message,
        }.get(card.gate_label)
        if _revision is not None and card.slug:
            try:
                # The CARD's session, not the runtime's. With one session per
                # slug these differ, and sending slug A's revision to whichever
                # session the console happened to consider "current" would hand
                # blog_writer a reason about an article that session never
                # worked on.
                RT.omni.send_message(card.session_id, _revision(card.slug, reason))
                state_mod.clear_decline(CFG, card.slug, card.gate_label)
                st.toast(f"Sent revision instructions for {card.slug}")
            except OmniError as exc:
                # The receipt survives, so the resume card below can retry.
                st.error(f"Rejected, but could not send the revision note: {exc}")
        else:
            st.toast(f"Rejected {card.slug or card.tool}")
    st.rerun()


def _edit_key(card, doc) -> str:
    """Widget key for one editable reviewed document.

    Keyed on the elicitation AND the file, so two social variants in one card
    do not share a buffer -- which would have the second overwrite the first.
    """
    return f"edit-{card.elicitation_id}-{doc.path.name}"


def _save_edits(card) -> bool:
    """Write any edited reviewed documents back to disk.

    Runs *before* the approval is sent, so the bytes the policy records as
    approved are the bytes on disk. A write that fails must abort the approval:
    approving copy that is not what the human edited is the exact failure this
    gate exists to prevent.

    :returns: ``True`` when everything is saved (or nothing changed).
    """
    ok = True
    for doc in card.reviewed:
        edited = st.session_state.get(_edit_key(card, doc))
        if edited is None or edited == doc.text:
            continue
        try:
            doc.path.write_text(edited, encoding="utf-8")
            st.toast(f"Saved edits to {doc.path.name}")
        except OSError as exc:
            st.error(f"Could not save {doc.path.name}: {exc}. Nothing approved.")
            ok = False
    return ok


def render_gates(snapshots: dict, owners: dict) -> list:
    """Every waiting gate across the whole fleet, oldest first.

    :param snapshots: ``session_id -> snapshot``.
    :param owners: ``session_id -> slug``, so a card with no slug of its own
        can still say which slug's session raised it.

    Merged then sorted, not sorted-then-concatenated: see ``gates.sort_cards``.
    """
    cards = []
    for sid, snapshot in snapshots.items():
        cards += gates_mod.cards_from_snapshot(
            snapshot, sid, CFG.content_root, cs.artifact_path,
            social_variants=cs.SOCIAL_VARIANTS, owner_slug=owners.get(sid, ""),
        )
    gates_mod.sort_cards(cards)
    if not cards:
        st.caption("Nothing awaiting you.")
        return cards
    for card in cards:
        render_gate_card(card)
    return cards


def render_progress(items: list[dict]) -> None:
    rows = prog.rows_from_items(items)
    if not rows:
        st.caption("No activity yet. Press Run Cycle to start one.")
        return
    for row in rows:
        if row.is_error:
            st.markdown(f":red[**{row.tool}**] :red[{row.text[:400]}]")
        elif row.is_text:
            st.markdown(f":gray[{row.text[:400]}]")
        else:
            detail = f" {row.detail}" if row.detail else ""
            st.markdown(f"{_mark(row.mark)} `{row.tool}`{detail}")


# -- main ------------------------------------------------------------------
PF = RT.preflight()
render_sidebar(PF)

st.title("Content Factory")

if not PF.backend_ready:
    st.markdown(":red[**backend not running**]")
    render_cold_start(PF)
    st.divider()
    with panel("Dashboard", f"\u27f3 {CFG.dashboard_interval} \u00b7 from disk"):
        render_dashboard()
    with panel("Approval Gates", "needs the server"):
        st.caption(
            "Pending approvals live in the server's memory, so this is empty until the "
            "backend is up. Nothing is lost: approved slugs and the daily ceiling are "
            f"persisted in `{CFG.state_dir.name}/console.db` and reload with the session."
        )
    with panel("Run progress", "needs the server"):
        st.caption("No active session.")
    st.stop()

if not RT.session_id and not RT.find_session():
    st.warning(
        "No console session exists on this server yet. Creating one starts with empty "
        "gate memory, so the first outbound post will need a fresh gate-1 approval."
    )
    if st.button("Create session", type="primary"):
        try:
            RT.create_session()
            st.rerun()
        except (state_mod.SessionLookupError, OmniError) as exc:
            st.error(str(exc))
    st.divider()
    with panel("Dashboard", f"\u27f3 {CFG.dashboard_interval} \u00b7 from disk"):
        render_dashboard()
    st.stop()

# A bundle edit the running server has not loaded is worth flagging: the agent
# is pre-registered at startup only.
if RT.server_started_at:
    changed = dash.bundle_is_newer_than(cs, CFG.content_root, RT.server_started_at)
    if changed:
        st.warning(
            "Changed since the server started: "
            + ", ".join(f"`{c}`" for c in changed[:4])
            + ". The agent is pre-registered at startup only, so restart the backend "
              "to pick these up: `factory restart-backend`."
        )

render_interrupted_gate()

try:
    SNAPSHOT = RT.omni.get(RT.session_id) if RT.session_id else {}
except OmniError as exc:
    SNAPSHOT = {}
    st.error(f"Could not read the session: {exc}")

PENDING = len(SNAPSHOT.get("pending_elicitations") or [])
STATUS = str(SNAPSHOT.get("status") or "")

# The fleet view, refreshed here so the status line, the Run button and the
# caption are right on the FIRST paint. Without this they rendered from an
# empty RT.statuses until the gates fragment had ticked once -- which is how
# "status idle" came to sit above three running slugs.
#
# One list call, not one GET per session: the list route carries `status` and
# `pending_elicitations_count` per row, which is exactly what this needs.
RT.refresh_fleet()

# Captured once per full rerun, for the fragment to compare against. It MUST be
# computed the same way the fragment computes its live value: this used to be
# `is_blocked(STATUS) or PENDING`, which reads the ANCHOR, while the fragment
# moved to reading the whole fleet. With three gates open on slug sessions the
# two could never agree, so the fragment fired st.rerun(scope="app") every 2
# seconds forever -- and a full app rerun on that cadence destroys button
# clicks, which is why Approve appeared to do nothing.
FLEET_BLOCKED = (any(state_mod.is_blocked(v) for v in RT.statuses.values())
                 or any(RT.gate_counts.values())
                 or state_mod.is_blocked(STATUS) or bool(PENDING))

top_left, top_mid, top_right = st.columns([3, 2.4, 1], vertical_alignment="bottom")
with top_left:
    # Three states, and the cog is the quickest read of which one you are in:
    # turning means the supervisor is working, stopped means it is not. A
    # parked session gets a *stopped* cog on purpose -- a gate is waiting on
    # you, and nothing is being done until you answer it.
    if PENDING:
        st.html(belt.cog_html(
            f"{PENDING} gate(s) awaiting you", running=False,
            color="var(--st-orange-text-color, #926C05)",
        ))
        st.caption(f"status `{STATUS or 'parked'}`")
    elif state_mod.is_busy(STATUS):
        st.html(belt.cog_html("cycle running", running=True))
        st.caption(f"status `{STATUS}`")
    elif state_mod.has_failed(STATUS):
        # A bare `status failed` is not actionable. The harness records the
        # reason as an `error` item, so read it back and say it here -- this is
        # how "Prompt is too long" stops looking like "the button is broken".
        st.html(belt.cog_html(
            "last turn failed", running=False,
            color="var(--st-red-text-color, #B02A2A)",
        ))
        FAILURE = _last_error()
        if FAILURE is not None:
            st.error(f"**{FAILURE.tool}** — {FAILURE.text}", icon=":material/error:")
            if prog.is_auth_failure(FAILURE):
                # A credential, not a broken run. The session is intact and the
                # same cycle retries cleanly once the token is refreshed, so
                # this must NOT read like the context-overflow case below, where
                # retrying can never work.
                command = prog.auth_command(FAILURE) or (
                    "databricks auth login --host <your-workspace-host>")
                st.warning(
                    "This is an expired credential, not a problem with the "
                    "factory. Nothing was lost and the session is fine: "
                    "re-authenticate, then press Run again.",
                    icon=":material/key_off:",
                )
                st.caption("Run this in a terminal, then come back:")
                st.code(command, language="bash")
                col_a, col_b = st.columns([2, 5])
                if col_a.button("I have re-authenticated", type="primary",
                                help="Re-reads the session and re-enables Run."):
                    # Drop every cached probe so the next render reflects the
                    # new credential rather than the failed one.
                    st.cache_data.clear()
                    RT.release_cycle()
                    st.rerun()
                col_b.caption(
                    "Run is already enabled — a failed turn is terminal, not busy. "
                    "This button just refreshes the view."
                )
            elif prog.is_context_overflow(FAILURE):
                # Retrying cannot work: every turn replays the same oversized
                # transcript. Say so, rather than letting Run Cycle be pressed
                # repeatedly to no effect.
                st.warning(
                    "This session's transcript no longer fits the model's context, so "
                    "**every** new cycle will fail the same way — pressing Run Cycle "
                    "again cannot help. Start a fresh session from the sidebar "
                    "(**Session → Start a fresh session**). Note that this clears gate "
                    "memory: approved slugs and the daily ceiling start over. Nothing "
                    "on disk is touched — the backlog, drafts and published articles "
                    "are all still there.",
                    icon=":material/info:",
                )
        else:
            st.caption(
                "The previous turn ended in failure and the harness recorded no "
                f"detail. Check `{CFG.launcher} logs host`."
            )
    else:
        # The FLEET's status, not the anchor's. This said `idle` while three
        # slugs were mid-cycle in their own sessions, because it read the
        # anchor -- and the belt, which reads the fleet, animated beside it.
        # Two widgets telling the operator different things about the same
        # factory is worse than either being slightly wrong.
        running = [s for s, v in RT.statuses.items() if state_mod.is_busy(v)]
        parked = [s for s, n in RT.gate_counts.items() if n]
        if running or parked or RT.registry.queue:
            bits = []
            if running:
                bits.append(f"**{len(running)} running**")
            if parked:
                bits.append(f"{len(parked)} at a gate")
            if RT.registry.queue:
                bits.append(f"{len(RT.registry.queue)} queued")
            st.markdown(" · ".join(bits))
        else:
            st.markdown(f"status `{STATUS or 'idle'}`")
with top_mid:
    # The plan comes from the same cached rows the Dashboard table renders, so
    # the menu can never offer a slug the table disagrees about.
    PLAN_ROWS, PLAN_TOTALS = _dashboard_data(_fingerprint())
    # Approvals come from the anchor here only to render the menu. The actual
    # dispatch re-derives them per slug from that slug's own session -- see
    # _fanout_message, where a union across sessions would be wrong.
    TARGETS = cycle_mod.plan(PLAN_ROWS, _gate1_approved(RT.anchor_session()),
                         _gate0_approved(RT.anchor_session()))
    CHOICES = cycle_mod.choices(TARGETS)
    # Fan-out: Run is about ADDING work, so what gates it is whether anything
    # in the current selection is not already running or queued -- not whether a
    # slot is free (the queue absorbs the overflow) and not whether some other
    # slug is busy (that is the whole point of fanning out). Leaving it lit with
    # nothing to add made pressing it look broken: it re-showed its own tooltip
    # and nothing happened.
    _BUSY_SLUGS = set(RT.registry.sessions) | set(RT.registry.queue)
    CAN_START = any(t.slug not in _BUSY_SLUGS for t in TARGETS)
    if CHOICES:
        CHOSEN = st.selectbox(
            "What to run", list(CHOICES),
            index=0, key="run_target", label_visibility="collapsed",
            disabled=not CAN_START,
            help="Every backlog entry that is not PUBLISHED, with the workflow "
                 "step it will pick up at. A part-finished slug resumes rather "
                 "than restarting from the outline.",
        )
    else:
        CHOSEN = None
        st.caption("Nothing to run -- every backlog entry is PUBLISHED.")

with top_right:
    if st.button("Run", type="primary",
                 disabled=not CAN_START or CHOSEN is None,
                 use_container_width=True,
                 help=f"Queues the selection. Up to {CFG.max_parallel} slugs run "
                      f"at once, each in its own session; the rest wait for a slot."):
        # Both paths now go through the queue. Even one slug is enqueued rather
        # than sent inline, so there is exactly one dispatch path to reason
        # about -- the scheduler's -- and one place the two caps are applied.
        wanted = ([t.slug for t in TARGETS] if CHOICES[CHOSEN] == cycle_mod.RUN_ALL
                  else [CHOICES[CHOSEN]])
        added = RT.enqueue(wanted)
        if not added:
            st.warning("Already running or queued.")
        else:
            st.toast(f"Queued {', '.join(added)}")
        st.rerun()

if CHOSEN is not None and CHOICES[CHOSEN] != cycle_mod.RUN_ALL:
    # Say where it will pick up, and why, before it is pressed -- resuming at
    # step 8 on an already-APPROVED slug is surprising without the reason.
    PICKED = next(t for t in TARGETS if t.slug == CHOICES[CHOSEN])
    st.caption(f"**step {PICKED.step}** — {PICKED.why}")
elif CHOSEN is not None:
    _pending = [t.slug for t in TARGETS if t.slug not in _BUSY_SLUGS]
    if _pending:
        st.caption(
            f"Starts {len(_pending)} more, **{CFG.max_parallel} at a time**, each in "
            f"its own session -- every approval gate still in force."
        )
    else:
        st.caption("Everything runnable is already running or queued.")

# What the fleet is ACTUALLY doing, named slug by slug. The old caption only
# described what Run *would* do, so a queued slug looked like a refusal rather
# than a slug waiting its turn.
if RT.registry.sessions or RT.registry.queue or RT.registry.failed:
    bits = []
    for slug in RT.registry.sessions:
        if RT.gate_counts.get(slug):
            bits.append(f":orange[{slug} - at a gate]")
        elif state_mod.is_busy(RT.statuses.get(slug, "")):
            bits.append(f":green[{slug} - running]")
        else:
            bits.append(f"{slug} - started")
    for slug in RT.registry.queue:
        bits.append(f":gray[{slug} - queued, waiting for a slot]")
    for slug, why in RT.registry.failed.items():
        bits.append(f":red[{slug} - failed: {why}]")
    st.caption(" \n".join("- " + b for b in bits))

# Rejected drafts waiting on a hand-edit. Above the panels, because it is the
# one thing on the page that is waiting on the human rather than the machine.
render_declined_drafts()

@st.fragment(run_every=CFG.dashboard_interval)
def dashboard_fragment() -> None:
    with panel("Dashboard", f"\u27f3 {CFG.dashboard_interval} \u00b7 from disk"):
        render_dashboard(running=_running_now())


dashboard_fragment()


def _fanout_message(rows: list[dict]):
    """``(slug, token) -> instruction``, for the scheduler to send.

    Each slug's resume point is computed from **its own** session's approvals,
    never a union across the fleet. The policy record lives in per-session
    state, so "gate 0 was approved for X" in session A proves nothing about
    session B -- feeding a union into ``plan`` would skip a re-approve that R11
    then DENIES, and the slug would stall with no visible cause.
    """
    def build(slug: str, token: str) -> str:
        sid = RT.registry.session_for(slug)
        gate1 = _gate1_approved(sid) if sid else frozenset()
        gate0 = _gate0_approved(sid) if sid else frozenset()
        targets = cycle_mod.plan(rows, gate1, gate0)
        for target in targets:
            if target.slug == slug:
                return cycle_mod.message(slug, targets, token)
        raise OmniError(f"{slug!r} is no longer a runnable backlog entry")
    return build


@st.fragment(run_every=CFG.gates_interval)
def gates_fragment() -> None:
    """Poll the fleet, draw its gates, and advance the queue.

    This is also where the scheduler lives. Streamlit has no background worker,
    so the 2s poll that already knows every session's status and gate count is
    the cheapest possible place to decide what to start next -- ``pump`` makes
    no reads of its own, it just consumes this.
    """
    badge = f"\u27f3 {CFG.gates_interval} \u00b7 from server"
    owners = {sid: RT.registry.slug_of(sid) for sid in RT.live_session_ids()}
    if not owners:
        with panel("Approval Gates", badge, count=0):
            st.caption("No session yet - press Run to start one.")
        return

    snapshots, errors = RT.omni.get_many(list(owners))
    if errors and not snapshots:
        # Count unknown rather than zero: "(0)" would claim there is nothing
        # waiting, which is exactly what an unreachable server cannot tell us.
        with panel("Approval Gates", badge):
            st.caption(f":red[{next(iter(errors.values()))}]")
        return

    statuses, gate_counts = {}, {}
    for sid, snap in snapshots.items():
        slug = owners.get(sid) or ""
        if not slug:
            continue
        statuses[slug] = str(snap.get("status") or "")
        gate_counts[slug] = len(snap.get("pending_elicitations") or [])

    anchor_snap = snapshots.get(RT.registry.anchor) or {}
    anchor_pending = len(anchor_snap.get("pending_elicitations") or [])
    waiting = sum(len(s.get("pending_elicitations") or []) for s in snapshots.values())
    if errors:
        # Same honesty rule as above, one level down: the count we DO have is a
        # floor, not a total, so it is shown as "N+" with the gap named.
        badge += f" \u00b7 {len(errors)} session(s) unreachable"
    with panel("Approval Gates", badge, count=None if errors else waiting):
        if errors:
            st.caption(f":orange[{waiting}+ waiting; {len(errors)} session(s) unreachable]")
        render_gates(snapshots, owners)

    # Advance the fleet: free finished slots, then start whatever the two caps
    # allow. Done after rendering so a card answered this tick is already gone
    # from gate_counts.
    rows, _totals = _dashboard_data(_fingerprint())
    terminal = {r.get("slug"): str(r.get("status") or "") in cycle_mod.TERMINAL
                for r in rows if r.get("slug")}
    RT.reconcile(statuses, gate_counts, terminal)
    if RT.registry.queue:
        shipped = len(cs.shipped_today(CFG.content_root))
        started = RT.pump(_fanout_message(rows), shipped_today=shipped)
        if started:
            st.toast("Started " + ", ".join(started))
            st.rerun(scope="app")
        elif RT.last_admission_note:
            st.caption(f":gray[{RT.last_admission_note}]")

    # The Run control and the status line live in the main script body, so they
    # are captured once per full rerun. The fragments keep polling, which means
    # a turn that ends mid-poll -- an auth failure is the common case -- leaves
    # a stale disabled button and a stale "cycle running" cog until the operator
    # reloads the page by hand. Rerunning the whole app the moment the live
    # blocked-ness diverges from the captured one fixes that without a reload.
    #
    # Self-limiting: after the app rerun the captured values match the live
    # ones, so the comparison is false again and this does not loop.
    # Like for like, or this never settles. See FLEET_BLOCKED in the main body.
    live_blocked = (any(state_mod.is_blocked(v) for v in statuses.values())
                    or bool(waiting)
                    or state_mod.is_blocked(str(anchor_snap.get("status") or ""))
                    or bool(anchor_pending))
    if live_blocked != FLEET_BLOCKED:
        st.rerun(scope="app")


gates_fragment()


@st.fragment(run_every=CFG.progress_interval)
def _progress_label(slug: str) -> str:
    """Slug plus a mark for what it is doing, so the picker shows the fleet."""
    if RT.gate_counts.get(slug):
        return f"{slug} \u23f8"          # parked on a gate
    if state_mod.is_busy(RT.statuses.get(slug, "")):
        return f"{slug} \u25cf"          # mid-turn
    return slug


def _progress_default(options: list[str]) -> int:
    """Which slug's transcript to show first: the one actually working.

    Busy beats parked beats merely-present, because the panel exists to show
    motion. Ties break on registry order, which is backlog order.
    """
    for wanted in (state_mod.is_busy, None):
        for i, slug in enumerate(options):
            if wanted is None:
                if RT.gate_counts.get(slug):
                    return i
            elif wanted(RT.statuses.get(slug, "")):
                return i
    return 0


def progress_fragment() -> None:
    badge = f"\u27f3 {CFG.progress_interval} \u00b7 from server"

    # One transcript at a time, chosen by slug. This polled RT.session_id -- the
    # slug-less anchor -- so with fan-out it reported "No activity yet" while
    # three slugs were mid-cycle, and on a fresh slate there is no anchor at all.
    #
    # A picker rather than aggregation on purpose: N x 40 items every 3s is the
    # one place merging the fleet would genuinely drag, and nobody reads three
    # transcripts at once.
    RT.refresh_fleet()
    options = list(RT.registry.sessions)
    if RT.registry.anchor:
        options.append("(console session)")
    if not options:
        with panel("Run progress", badge):
            st.caption("No session yet. Press Run to start one.")
        return

    with panel("Run progress", badge):
        if len(options) > 1:
            chosen = st.radio(
                "Transcript", options, horizontal=True,
                index=_progress_default(options),
                key="progress_slug", label_visibility="collapsed",
                format_func=_progress_label,
            )
        else:
            chosen = options[0]
            st.caption(f"`{chosen}`")

        sid = (RT.registry.anchor if chosen == "(console session)"
               else RT.registry.session_for(chosen))
        if not sid:
            st.caption("That session has gone; pick another.")
            return
        try:
            items = RT.omni.list_items(sid, limit=40)
        except OmniError as exc:
            st.caption(f":red[{exc}]")
            return
        render_progress(items)


progress_fragment()
