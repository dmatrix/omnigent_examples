"""Custom policy: the content factory's publish gate.

THREE HUMAN GATES, in workflow order:

1. **Gate 1 — the draft (R5).** ASK on ``update_backlog(status="APPROVED")``.
   The editor has returned PASS; this is where a human reads the staged draft,
   applies any edits of their own to it, and signs off. Approving that write is
   the signature.
2. **Social derivation — ordering only (R6, R7).** Short-form copy is derived
   from the draft *as the human left it*, so it may not be generated before
   gate 1. R6 guards the ``social_writer`` delegation: DENY when no draft in
   this session is human-approved, ALLOW otherwise. It does NOT ask -- that
   card was removed because gate 1 had just signed the same draft and no new
   artifact existed yet to review. R7 is the slug-exact backstop on
   ``save_artifact(kind="social")``, so skipping the delegation does not route
   around gate 1. The human reads the copy itself at gate 2b.
3. **Gate 3 — shipping (R1, R2).** ``publish_content`` and ``post_social``
   face the original three rules.

Everything before gate 1 still produces freely: ``read_backlog``,
``read_artifact``, outline/draft/cycle staging and every ``update_backlog``
status other than ``APPROVED`` and ``PUBLISHED`` run with no human at all.

R4 is the odd rule out — not a gate. It checks the one ``update_backlog`` call
that is not a description of work but a *claim that the work finished*: the
terminal ``PUBLISHED`` status. It answers DENY or ALLOW, never ASK, so it adds
no human to the path.

The ordering is what makes gates 1 and 2 interlock. Because R5 ASKs on the
``APPROVED`` write, that write cannot succeed without a human, and the
``_publish_gate_approved_slugs`` record is written on its *result*. So a slug
in that record is not merely "the editor passed it" — it is "a human signed
it off". R6, R7 and R1 all read the same record, which is why social
derivation and gate 3 inherit gate 1's signature for free.

All cross-turn state lives in ``session_state``, mutated only through
``state_updates``, under two deliberately separate scopes:

- ``_publish_gate_cycle_slugs`` — CYCLE-scoped (one UTC day). The ceiling's
  record. Resets at midnight, which is the point of it.
- ``_publish_gate_ship_progress`` — SESSION-scoped, per slug. What this session
  has actually watched ship. R4's record. Never resets inside a session,
  because an article does not become unshipped at midnight.

Mixing those two scopes would be a bug: see R4's docstring.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from omnigent.policies.schema import PolicyCallable, PolicyEvent, PolicyResponse

# An explicit ALLOW, not ``None``. There is no distinct ABSTAIN verdict:
# ``_coerce_to_policy_result`` (policies/function.py) maps ``None`` to ALLOW and
# calls it a "defensive fallback". ALLOW masks nothing — the engine accumulates
# ASKs across policies and short-circuits only on DENY.
_ALLOW: PolicyResponse = {"result": "ALLOW"}

# ``session_state`` keys. Deliberately NOT prefixed ``_policy_`` — the engine
# reserves that prefix for approval checkpoints it writes itself.
_APPROVED_SLUGS_KEY = "_publish_gate_approved_slugs"
# Holds {<slug>: {"staged": [...], "published": bool, "posted": [...]}} — what
# this SESSION has watched actually ship, per article. Deliberately NOT
# cycle-scoped: R4 asks "did this ship?", and the answer does not change at
# midnight the way a daily ceiling would.
_SHIP_PROGRESS_KEY = "_publish_gate_ship_progress"

#: Slugs whose *social copy* a human approved, which is a different fact from
#: ``_APPROVED_SLUGS_KEY`` (the blog draft). Gate 1 signs off the article; gate
#: 2b signs off the short-form copy derived from it. Keeping them apart is what
#: lets a human approve the article and still reject the tweet.
_SOCIAL_APPROVED_KEY = "_publish_gate_social_approved_slugs"

#: Slugs whose *outline* a human approved (gate 0 / R10), which is a third,
#: separate fact. Gate 0 signs off the angle before drafting is paid for, gate 1
#: signs off the finished article, gate 2b signs off the short-form copy. Keeping
#: all three apart is what lets a human approve an angle and still reject the
#: draft written from it.
_OUTLINE_APPROVED_KEY = "_publish_gate_outline_approved_slugs"

_PUBLISH_CONTENT = "publish_content"
_POST_SOCIAL = "post_social"
_UPDATE_BACKLOG = "update_backlog"
_SAVE_ARTIFACT = "save_artifact"
_REQUEST_OUTLINE_APPROVAL = "request_outline_approval"
# Delegation to a sub-agent is a tool call like any other: the harness-native
# Task/subagent tool is not used, so ``social_writer`` is reached through
# ``sys_session_send(agent="social_writer", ...)``. That makes gate 2 gateable
# BEFORE the sub-agent runs, rather than after its tokens are spent.
_SOCIAL_REVIEW = "request_social_approval"
_SESSION_SEND = "sys_session_send"
_SOCIAL_WRITER = "social_writer"
_GUARDED_TOOLS = frozenset({_PUBLISH_CONTENT, _POST_SOCIAL})
_APPROVED_STATUS = "APPROVED"
_PUBLISHED_STATUS = "PUBLISHED"
# The channels post_social accepts, and therefore the social variants
# save_artifact can stage. Kept in sync with both tools by hand.
_SOCIAL_CHANNELS = ("x", "linkedin")


def _tool_name(event: PolicyEvent) -> str:
    """Resolve the tool identity across both enforcement paths.

    Prefer ``target`` (the dispatched identity, which an earlier policy cannot
    have rewritten); fall back to the payload, which the runner-local inner
    gate shapes differently from the server engine.
    """
    target = event.get("target")
    if isinstance(target, str) and target:
        return _bare_tool(target)
    data = event.get("data")
    if isinstance(data, dict):
        for key in ("name", "tool"):
            value = data.get(key)
            if isinstance(value, str) and value:
                return _bare_tool(value)
    return ""


#: Namespace prefixes a harness may wrap a tool name in before it reaches a
#: policy. The agent's own tools surface over MCP as
#: ``mcp__<server>__<tool>`` on some harnesses and bare on others.
_TOOL_PREFIX = re.compile(r"^(?:mcp__[^_]+(?:_[^_]+)*?__|functions\.|tool:)")


def _bare_tool(name: str) -> str:
    """Strip any harness namespace from a tool name.

    **Not cosmetic.** Every rule in this policy compares the tool name against
    a bare constant, so a namespaced name silently matches nothing and the
    whole policy degrades to ALLOW. That happened: the social-copy gate (R8)
    saw ``mcp__omnigent__request_social_approval``, fell through to ALLOW, and
    the tool ran unguarded. The supervisor then read the tool's successful
    return as the approval and announced "GATE 2b cleared" with no card ever
    raised and no human having read the copy.

    Failing open on a name mismatch is the worst possible default for a policy
    whose job is to stop things, so the normalisation happens once, here, where
    every rule gets it.
    """
    bare = _TOOL_PREFIX.sub("", name.strip())
    return bare or name.strip()


def _tool_args(data: object) -> dict[str, Any]:  # type: ignore[explicit-any]
    """Extract a tool-call argument dict from an event payload."""
    if not isinstance(data, dict):
        return {}
    args = data.get("arguments")
    # Inner path: ``data`` already *is* the argument dict.
    return args if isinstance(args, dict) else data


def _result_payload(data: object) -> object:
    """Parse a ``tool_result`` payload, server- or runner-shaped."""
    inner = data["result"] if isinstance(data, dict) and "result" in data else data
    if isinstance(inner, str):
        try:
            return json.loads(inner)
        except (ValueError, TypeError):
            return inner
    return inner


def _succeeded(payload: object) -> bool:
    """True only for a result dict carrying no ``error``.

    Every content-factory tool returns a dict and flags failure with ``error``.
    Anything else counts as failure, so this gate fails closed: an unconfirmed
    ``update_backlog`` never unlocks ``post_social``.
    """
    return isinstance(payload, dict) and not payload.get("error")


def _state_available(event: PolicyEvent) -> bool:
    """Whether this event's ``session_state`` is authoritative.

    ``_build_event`` (policies/function.py) flattens an absent
    ``session_state`` to ``{}``, so an empty dict alone is ambiguous: "server
    engine, nothing approved yet" or "runner-local gate, no state at all".
    ``conversation_id`` disambiguates — the engine injects it on every
    ``evaluate`` (runtime/policies/engine.py) and it is documented as ``None``
    "only in contexts with no engine", i.e. exactly the runner-local gate.
    """
    context = event.get("context") or {}
    conversation_id = context.get("conversation_id")
    return isinstance(conversation_id, str) and bool(conversation_id)


def _read_state(state: dict[str, object], key: str) -> object:
    """Decode one ``session_state`` value; ``None`` when absent or corrupt."""
    raw = state.get(key)
    try:
        return json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        return None


def _social_approved_slugs(state: dict[str, object]) -> list[str]:
    """Slugs whose staged social copy a human approved (gate 2b / R8).

    Decoded exactly like :func:`_approved_slugs`, through ``_read_state``, so
    both records survive the same JSON-encoded round trip.
    """
    value = _read_state(state, _SOCIAL_APPROVED_KEY)
    return [str(item) for item in value] if isinstance(value, list) else []


def _outline_approved_slugs(state: dict[str, object]) -> list[str]:
    """Slugs whose staged outline a human approved (gate 0 / R10).

    Decoded exactly like :func:`_approved_slugs`, through ``_read_state``, so
    all three approval records survive the same JSON-encoded round trip.
    """
    value = _read_state(state, _OUTLINE_APPROVED_KEY)
    return [str(item) for item in value] if isinstance(value, list) else []


def _approved_slugs(state: dict[str, object]) -> list[str]:
    """Slugs this session has seen reach ``APPROVED``."""
    value = _read_state(state, _APPROVED_SLUGS_KEY)
    return [str(item) for item in value] if isinstance(value, list) else []


def _ship_progress(state: dict[str, object]) -> dict[str, dict[str, object]]:
    """Per-slug shipping progress this session has witnessed.

    Shape: ``{slug: {"staged": [...], "published": bool, "posted": [...]}}``.
    Decoded defensively — a corrupt or foreign value reads as "nothing has
    shipped", which makes R4 fail closed.
    """
    value = _read_state(state, _SHIP_PROGRESS_KEY)
    if not isinstance(value, dict):
        return {}
    progress: dict[str, dict[str, object]] = {}
    for slug, entry in value.items():
        if isinstance(entry, dict):
            progress[str(slug)] = dict(entry)
    return progress


def _entry_channels(entry: dict[str, object], key: str) -> list[str]:
    """Read a channel list out of one progress entry."""
    value = entry.get(key)
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item) in _SOCIAL_CHANNELS]


def _ship_completion(progress: dict[str, dict[str, object]], slug: str) -> tuple[bool, str]:
    """Has ``slug`` FULLY shipped in this session? Plus why not, if not.

    "Fully" is the whole point of R4, and it means two things together:

    1. ``publish_content`` succeeded for the slug, and
    2. every social variant the cycle STAGED for it was then posted.

    Condition 2 is keyed on what was staged rather than on a fixed list of
    channels, because a cycle may legitimately produce only one variant — and
    a post that was never written cannot be demanded. The honest limit of that
    choice: an article for which NO social variant was staged counts as
    complete once published, so R4 cannot tell "this article had no social
    copy by design" from "step 10 was skipped entirely". It still catches the
    realistic failure, which is social copy staged and then never posted.
    """
    entry = progress.get(slug) or {}
    if not entry:
        return False, (
            "this session has recorded no successful publish_content or "
            "post_social for it at all"
        )
    if not entry.get("published"):
        return False, "publish_content has not succeeded for it in this session"
    posted = set(_entry_channels(entry, "posted"))
    outstanding = [
        channel for channel in _entry_channels(entry, "staged") if channel not in posted
    ]
    if outstanding:
        return False, (
            f"publish_content succeeded, but the staged {', '.join(outstanding)} "
            f"post(s) were never posted — the article is only half shipped"
        )
    return True, ""


def _artifact_kind(tool: str, channel: str) -> str:
    """Name the artifact a guarded call is about to ship."""
    if tool == _POST_SOCIAL:
        return f"{channel or 'social'} short-form post"
    return "long-form blog draft (plus any staged social variants)"


def _decide_published_claim(
    event: PolicyEvent, args: dict[str, Any], state: dict[str, object]
) -> PolicyResponse:  # type: ignore[explicit-any]
    """R4 — DENY a ``PUBLISHED`` claim this session cannot show actually shipped.

    ``PUBLISHED`` is the one ``update_backlog`` status that is not a
    description of work but an assertion that the work finished — and it is
    the status a status dashboard reads. Step 13 of the supervisor prompt is
    the only thing that orders it correctly, and a prompt is not enforcement:
    a model under pressure can write it optimistically. R4 makes it
    structural.

    Scope matters, and getting it wrong here produces FALSE DENIALS of
    legitimate writes. Two records could back this rule and only one is
    right:

    - the ceiling's ``_publish_gate_cycle_slugs`` is CYCLE-scoped and resets
      at UTC midnight, so a publish at 23:59 and its status write at 00:01
      would be refused — and the first call of each new cycle would reset it
      out from under a perfectly good article.
    - ``_publish_gate_ship_progress`` is SESSION-scoped, and in the normal
      flow the publish and this write happen in the same session moments
      apart (steps 12 and 13).

    So R4 reads the session-scoped record, matching R1's existing scope: one
    story for "what this session witnessed", with the cycle scope left to the
    ceiling that needs it.

    When a LEGITIMATE ``PUBLISHED`` write is still refused: when the publish
    happened in a DIFFERENT session from the status write. The daily schedule
    uses ``session_mode: new``, so if a cycle ships an article and then dies
    before step 13, a later session cannot close the entry out — exactly as a
    later session cannot post social copy for an article it did not watch
    reach ``APPROVED`` (R1). Re-run the cycle, or edit ``backlog.md`` by hand.

    And what R4 is NOT: a security boundary. It gates a tool call, so it says
    nothing about an agent that edits ``backlog.md`` directly and never calls
    ``update_backlog`` at all. The caveat still holds; only its mechanism has
    changed. It used to be the supervisor's own ``os_env: caller_process`` with
    ``sandbox: none``, which handed it the framework's ``sys_os_*`` tools --
    and a real run used exactly that to rewrite a sub-agent's config. No agent
    in this bundle declares ``os_env`` now. What remains is ``blog_writer``,
    which runs ``harness: codex``: Codex's own ``apply_patch`` is not an
    Omnigent tool, is not gated by any policy (native calls arrive already
    executed), and can write anywhere in the workspace. So the supervisor is
    one delegation hop from a direct ``backlog.md`` edit. R4 raises the floor
    on careless optimism; it does not stop a determined agent.
    """
    # Routing by status is _decide_backlog_write's job, so by the time R4 runs
    # the status IS PUBLISHED. READY, DRAFTED and EDITED never reach here at
    # all; APPROVED goes to gate 1 (R5) instead.
    #
    # Stateful, so it defers on the runner-local path exactly as R1 does
    # — a rule that DENIED on permanently-absent state would fail every
    # PUBLISHED write there. Note the honest cost, which R1 does not pay:
    # there is no coarse backstop on update_backlog, so a deferred R4 means
    # the write goes through unchecked locally.
    if not _state_available(event):
        return _ALLOW

    slug = str(args.get("slug", "")).strip() or "(no slug given)"
    complete, unfinished_because = _ship_completion(_ship_progress(state), slug)
    if complete:
        return _ALLOW
    return {
        "result": "DENY",
        "reason": (
            f"Refusing to record '{slug}' as {_PUBLISHED_STATUS}: "
            f"{unfinished_because}. {_PUBLISHED_STATUS} is a record of what "
            f"shipped, not of what was intended, so it is only written once "
            f"publish_content and every staged social post have actually "
            f"succeeded in this session. Leave the entry at "
            f"{_APPROVED_STATUS} and report what did not ship."
        ),
    }


def _decide_draft_approval(
    args: dict[str, Any],
) -> PolicyResponse:  # type: ignore[explicit-any]
    """R5 — GATE 1. ASK before recording a draft as ``APPROVED``.

    The editor's PASS is a machine verdict, and until now it flowed straight
    into the backlog: step 8 wrote ``APPROVED`` unattended, and R1 read that
    write as the warrant for everything downstream. One model's opinion was
    therefore the only thing standing between a draft and an outbound post.

    R5 puts a human in that position instead. The ``APPROVED`` write is a good
    place for it because it is already the workflow's hinge — the thing R1,
    R6 and R7 all key on — so one ASK here governs every later rule without
    any of them needing to know a human was involved.

    Deliberately STATELESS, unlike every other stateful rule in this module.
    Two consequences, both wanted:

    - it fires identically on the runner-local path, where ``session_state``
      is permanently empty. Gate 1 is the one gate with no coarse builtin
      behind it (``guarded_tools`` names only the two shipping tools), so a
      rule that deferred locally would leave gate 1 missing entirely there.
    - a repeated ``APPROVED`` write for a slug already approved ASKs again.
      Harmless — re-signing something you already signed — and much better
      than the alternative failure, which is a second cycle for the same slug
      quietly inheriting the first cycle's signature.

    The reason text names the staged draft path on purpose: the human's edits
    go into that file, and gate 2 derives social copy from the file as it
    stands. Approving without reading it is possible, as with any ASK; the
    point is that the factory cannot proceed without someone choosing to.
    """
    slug = str(args.get("slug", "")).strip() or "(no slug given)"
    return {
        "result": "ASK",
        "reason": (
            f"The editor returned PASS for '{slug}', and recording it as "
            f"{_APPROVED_STATUS} is this factory's first human gate — the "
            f"signature that says this draft is the one you want. The draft is "
            f"staged at artifacts/drafts/{slug}.md: read it now and apply any "
            f"edits of your own to that file, because the social copy is "
            f"derived from it as it stands when you approve. Nothing is "
            f"published by this call. Approve '{slug}' as {_APPROVED_STATUS}?"
        ),
    }


def _send_target_agent(
    args: dict[str, Any],
) -> str:  # type: ignore[explicit-any]
    """The sub-agent a ``sys_session_send`` call is addressed to.

    Named mode passes ``agent``; ``session_id`` mode continues an existing
    child and carries no agent name, which reads as "" here and so is not
    gated. That is a real hole in gate 2 and is documented as one: a social
    derivation could be driven as a follow-up turn on an already-open
    ``social_writer`` session. R7 is what catches the output of such a turn.
    """
    value = args.get("agent")
    return str(value).strip() if isinstance(value, str) else ""


def _decide_social_derivation(
    event: PolicyEvent, args: dict[str, Any], state: dict[str, object]
) -> PolicyResponse:  # type: ignore[explicit-any]
    """R6 — order, not approval. Refuse ``social_writer`` before gate 1.

    Short-form copy is a derivative of the long-form draft, so it must be
    derived from the version the human signed off — including edits they made
    to the staged file at gate 1. That ordering is the whole rule, and it is
    now the ONLY thing this rule enforces.

    **This rule no longer ASKs.** It used to raise a card before the
    delegation, which meant the human approved the draft at gate 1 and was
    immediately asked to approve sending that same draft onward — a second
    signature on one decision, collected before any new artifact existed. The
    flow is now: gate 1 signs the draft, copy is derived unattended, gate 2b
    is where the copy itself is read and approved or edited.

    DENY when nothing is approved, ALLOW otherwise. Delegations to
    ``blog_writer`` and ``editor`` were always untouched: drafting and
    reviewing are the unattended part of the cycle.

    What this costs: the DENY is stateful, so it defers on the runner-local
    path exactly as R1/R4 do. The removed ASK was stateless and was what
    kept *something* in front of ``social_writer`` there. On that path this
    rule now abstains entirely — gate 2b (which has a builtin backstop) and
    gate 3 are what stand between a local run and anything shipping outward.

    Why the DENY is coarse ("no approved draft at all") rather than slug-exact:
    ``sys_session_send`` carries prose, not a ``slug`` argument, so being
    slug-exact here would mean guessing a slug out of that prose and refusing
    on the guess, which turns a parsing miss into a blocked cycle. R7 does the
    exact check where there is a real ``slug`` argument to do it on.
    """
    if _send_target_agent(args) != _SOCIAL_WRITER:
        return _ALLOW

    if _state_available(event):
        approved = _approved_slugs(state)
        if not approved:
            return {
                "result": "DENY",
                "reason": (
                    f"Deriving social copy is denied: no draft has been "
                    f"human-approved in this session, so there is no signed-off "
                    f"long-form post for short-form copy to be derived from. "
                    f"Get a PASS from the editor, then approve the "
                    f"{_APPROVED_STATUS} backlog write (gate 1) and try again."
                ),
            }
    # Approved: derive silently. This used to ASK, and the card was redundant
    # -- it re-asked a question gate 1 had just answered, before there was
    # anything new to look at. Gate 1 already lets the human edit the staged
    # draft and signs the disk contents; gate 2b is where they read the copy
    # this call produces. Asking in between bought no information and cost an
    # approval. The DENY above is the part that carried the safety property,
    # and it stays: copy still cannot be derived from an unsigned draft.
    return _ALLOW


def _decide_social_staging(
    event: PolicyEvent, args: dict[str, Any], state: dict[str, object]
) -> PolicyResponse:  # type: ignore[explicit-any]
    """R7 — GATE 2's backstop. DENY staging social copy for an unapproved slug.

    R6 gates the normal route to social copy. This gates the *artifact*, and
    it is slug-exact because ``save_artifact`` takes a ``slug``. It covers the
    cases R6 structurally cannot: a ``session_id``-mode send to an already-open
    ``social_writer`` session, and a supervisor that writes the copy itself in
    violation of its own prompt.

    ALLOW, not ASK, for an approved slug. Gate 2 is one gate, not two: the
    human already signed the draft at gate 1, and asking again per staged
    variant would turn
    one article's social copy into three prompts.

    ``draft`` is gated too, by :func:`_decide_draft_staging` (R11), which this
    function delegates to. The remaining kinds — outline, cycle, dashboard —
    stay entirely free, which is what keeps the producing tier unattended.
    """
    kind = str(args.get("kind", "")).strip().lower()
    if kind == "draft":
        return _decide_draft_staging(event, args, state)
    if kind != "social":
        return _ALLOW

    # Stateful, so it defers locally like the rest. R6 no longer asks either,
    # so on the runner-local path nothing here stands in front of social
    # derivation -- gate 2b and gate 3 are what still gate that path.
    if not _state_available(event):
        return _ALLOW

    slug = str(args.get("slug", "")).strip() or "(no slug given)"
    if slug in _approved_slugs(state):
        return _ALLOW
    return {
        "result": "DENY",
        "reason": (
            f"Refusing to stage social copy for '{slug}': this session has no "
            f"human-approved {_APPROVED_STATUS} write for it, so the draft it "
            f"would cite has not been signed off. Short-form content cannot "
            f"precede the long-form post it derives from."
        ),
    }


def _decide_draft_staging(
    event: PolicyEvent, args: dict[str, Any], state: dict[str, object]
) -> PolicyResponse:  # type: ignore[explicit-any]
    """R11 — GATE 0's backstop. DENY staging a draft for an unoutlined slug.

    Gate 0 (R10) raises the card; this is what makes skipping it impossible.
    Drafting is the expensive step, so the rule guards the *artifact* that marks
    drafting as done rather than trusting the supervisor to ask first.
    Slug-exact, because ``save_artifact`` takes a ``slug``.

    Shaped exactly like R7: stateful, and therefore deferring when state is
    unavailable rather than judging on state known to be missing. R10's
    stateless ASK is what still covers gate 0 on the runner-local path.

    A revision round re-stages the draft repeatedly and each of those passes,
    since the outline approval is recorded once and holds for the slug. Gate 0
    is one gate, not one per draft revision.
    """
    if not _state_available(event):
        return _ALLOW

    slug = str(args.get("slug", "")).strip() or "(no slug given)"
    if slug in _outline_approved_slugs(state):
        return _ALLOW
    return {
        "result": "DENY",
        "reason": (
            f"Refusing to stage a draft for '{slug}': this session has no "
            f"human-approved outline for it, so nobody has signed off the "
            f"angle. Stage the outline, call "
            f"request_outline_approval(slug='{slug}') and have it approved "
            f"before drafting. Drafting is the expensive step, and the outline "
            f"gate is the cheap place to reject a wrong angle."
        ),
    }


def _decide_backlog_write(
    event: PolicyEvent, args: dict[str, Any], state: dict[str, object]
) -> PolicyResponse:  # type: ignore[explicit-any]
    """Route one ``update_backlog`` write by the status it claims.

    Two of the six statuses are interesting and for opposite reasons:
    ``APPROVED`` is a decision someone should make (gate 1, R5, ASK), and
    ``PUBLISHED`` is a claim that must be true (R4, DENY or ALLOW). ``READY``,
    ``OUTLINED``, ``DRAFTED`` and ``EDITED`` describe work in progress and are
    never gated -- ``OUTLINED`` included, because the human signature for the
    outline is recorded by R10 on ``request_outline_approval``, not by the
    status write that follows it.
    """
    status = str(args.get("status", "")).strip().upper()
    if status == _PUBLISHED_STATUS:
        return _decide_published_claim(event, args, state)
    if status == _APPROVED_STATUS:
        return _decide_draft_approval(args)
    return _ALLOW


def _decide_social_review(event: PolicyEvent, args: dict,
                          state: dict[str, object]) -> PolicyResponse:
    """R8 — GATE 2b. Ask a human to approve the staged social copy.

    **The hole this closes.** R6 permits the *delegation* to
    ``social_writer``, which happens before any copy exists, and R7 then ALLOWs
    each ``save_artifact(kind="social")`` on purpose so one article does not
    become three prompts. Nothing in between ever showed the human the text.
    Four social files reached ``artifacts/social/`` with no approval recorded
    against any of them, and the first human look came at gate 3 next to the
    irreversible post.

    This is the social twin of R5: it ASKS on a cheap, explicit call whose only
    job is to carry a verdict, and :func:`_record_social_approval` writes the
    record on the *result*. A declined call records nothing, because the engine
    withholds ``state_updates`` from an unapproved call, so R9 keeps refusing
    ``post_social`` until the copy is genuinely signed off.

    The ASK is **stateless**, like R5, so the gate still appears on the
    runner-local path where ``session_state`` is permanently empty. Only the
    DENY below is stateful, and it defers when state is unavailable rather than
    judging on state it knows is missing.
    """
    slug = str(args.get("slug", "")).strip() or "(no slug given)"

    if _state_available(event) and slug not in _approved_slugs(state):
        return {
            "result": "DENY",
            "reason": (
                f"Refusing to review social copy for '{slug}': this session has "
                f"no human-approved {_APPROVED_STATUS} write for it, so the "
                f"article the copy derives from has not cleared gate 1. Approve "
                f"the draft first."
            ),
        }

    return {
        "result": "ASK",
        "reason": (
            # Name the tool. The console recovers the tool identity from this
            # reason when the elicitation preview omits it, and without the
            # name the card fell back to showing the blog draft -- so a human
            # approving social copy was shown the article instead, and read the
            # card as a blog re-approval.
            f"request_social_approval: R8 — human approval required for the "
            f"social copy of '{slug}'. The "
            f"staged variants are at artifacts/social/{slug}-x.md and "
            f"artifacts/social/{slug}-linkedin.md; read them as they stand. "
            f"Approving records the copy as signed off and lets gate 3 post it. "
            f"Declining returns your reason to the supervisor, which must send it "
            f"to social_writer, re-stage the copy, and ask again. Nothing is "
            f"posted either way."
        ),
    }


def _decide_outline_review(event: PolicyEvent, args: dict,
                           state: dict[str, object]) -> PolicyResponse:
    """R10 — GATE 0. Ask a human to approve the staged outline.

    **The hole this closes.** Before this gate the first human decision in a
    cycle arrived at gate 1, after a full draft and an editor loop had already
    been paid for. A wrong *angle* therefore cost the same as a wrong sentence:
    one slug ran 22 editor rounds and $61 without ever passing, and no earlier
    point let a human say "wrong angle, start over".

    This is the outline twin of R8. It ASKS on a cheap, explicit call whose only
    job is to carry a verdict, and :func:`_record_outline_approval` writes the
    record on the *result*. A declined call records nothing, because the engine
    withholds ``state_updates`` from an unapproved call, so R11 keeps refusing
    ``save_artifact(kind="draft")`` until the angle is genuinely signed off.

    The ASK is **stateless**, like R5 and R8, so the gate still appears on the
    runner-local path where ``session_state`` is permanently empty. Unlike R8
    there is no stateful DENY in front of it: an outline is the first artifact
    in the cycle, so there is no earlier approval it could depend on.
    """
    slug = str(args.get("slug", "")).strip() or "(no slug given)"

    return {
        "result": "ASK",
        "reason": (
            # Name the tool, for the same reason R8 does: the console recovers
            # the tool identity from this reason when the elicitation preview
            # omits it, and without the name the card falls back to showing the
            # blog draft -- so a human approving an outline would be shown the
            # article instead.
            f"request_outline_approval: R10 — human approval required for the "
            f"outline of '{slug}'. The staged outline is at "
            f"artifacts/outlines/{slug}.md; read it as it stands. Approving "
            f"records the angle as signed off and lets drafting begin. "
            f"Declining returns your reason to the supervisor, which must send "
            f"it to blog_writer, re-stage the outline, and ask again. No draft "
            f"is written either way, which is the point: this is the cheap "
            f"place to reject an angle."
        ),
    }


def _decide_tool_call(event: PolicyEvent) -> PolicyResponse:
    """Dispatch a ``tool_call`` to the rule that owns its tool.

    Four of the five branches own a tool outright — ``update_backlog``
    (gate 1 / R4), ``sys_session_send`` (gate 2 / R6), ``save_artifact``
    (gate 2 / R7) — and only the last one chains, applying R1 (DENY) and then
    R2 (ASK) to the two shipping tools of gate 3.
    """
    tool = _tool_name(event)
    args = _tool_args(event.get("data"))
    state = event.get("session_state") or {}

    # Each of these owns a DIFFERENT tool from gate 3's guarded pair, so they
    # are early branches rather than conditions threaded through the chain
    # below. Any of them may ALLOW: _decide_backlog_write passes every status
    # but two, _decide_social_derivation passes every agent but social_writer,
    # and _decide_social_staging passes every artifact kind but social.
    if tool == _UPDATE_BACKLOG:
        return _decide_backlog_write(event, args, state)
    if tool == _SESSION_SEND:
        return _decide_social_derivation(event, args, state)
    if tool == _SAVE_ARTIFACT:
        return _decide_social_staging(event, args, state)
    if tool == _SOCIAL_REVIEW:
        return _decide_social_review(event, args, state)
    if tool == _REQUEST_OUTLINE_APPROVAL:
        return _decide_outline_review(event, args, state)

    # The rest of the producing tier — read_backlog and read_artifact — is
    # absent from _GUARDED_TOOLS and falls out here, ungated, on every call.
    if tool not in _GUARDED_TOOLS:
        return _ALLOW

    slug = str(args.get("slug", "")).strip() or "(no slug given)"

    # R1 is stateful, and only the server engine persists state. The
    # runner-local gate builds a fresh EvaluationContext per call and drops
    # returned state_updates (runner/policy.py), so its session_state is
    # permanently {} — deciding R1 there would deny EVERY post_social, a
    # properly approved one included. Every stateful rule therefore defers
    # when state is unavailable (R4, R6 and R7 do the same) rather than judge
    # on state known to be missing. R5 is the exception because it is
    # stateless, which is how gate 1 survives the local path intact.
    #
    # Not a hole for gate 3: stateless R2 below still ASKs on every guarded
    # call there, as does the guarded_tools risk_score layer.
    # A present-but-empty state on the server is a different case and still
    # denies — that is R1's point.
    if _state_available(event):
        # R1 — short-form content may not precede the post it cites.
        if tool == _POST_SOCIAL and slug not in _approved_slugs(state):
            return {
                "result": "DENY",
                "reason": (
                    f"Posting social content for '{slug}' is denied: no successful "
                    f"update_backlog(slug='{slug}', status='{_APPROVED_STATUS}') in "
                    f"this session, so the blog post for '{slug}' has not cleared "
                    f"gate 1 and is not approved yet. Short-form content cannot "
                    f"precede the long-form post it cites."
                ),
            }

        # R9 — the copy itself must be signed off, not just the article. R1
        # above checks gate 1 (the draft); this checks gate 2b (the text that
        # will actually be posted). Both are required: a human can approve an
        # article and still reject the tweet derived from it.
        if tool == _POST_SOCIAL and slug not in _social_approved_slugs(state):
            return {
                "result": "DENY",
                "reason": (
                    f"Posting social content for '{slug}' is denied: its staged "
                    f"copy was never approved. Call "
                    f"request_social_approval(slug='{slug}') and get a human "
                    f"verdict on the text first. An approved article does not "
                    f"imply approved short-form copy."
                ),
            }

        # The per-cycle article ceiling (R3) used to sit here. It was removed,
        # not relaxed: it could not survive one session per slug. Every record
        # this policy keeps lives in per-session ``session_state``, so with
        # fan-out each session counted only its OWN article and the ceiling
        # never fired -- measured at a ceiling of 3, the fourth article is
        # DENIED sequentially and ALLOWED across four sessions. A limit that
        # silently stops applying is worse than no limit, so it moved to the
        # console, which counts shipping receipts on DISK via
        # ``content_store.shipped_today`` and therefore sees every session.

    # R2 — anything else that ships needs a human signature.
    channel = str(args.get("channel", "")).strip()
    return {
        "result": "ASK",
        "reason": (
            f"{tool} is about to ship the {_artifact_kind(tool, channel)} for "
            f"'{slug}'. Drafting, editing and staging run unattended, but "
            f"publication requires a human signature. Approve?"
        ),
    }


def _record_approved_slug(event: PolicyEvent, payload: object) -> PolicyResponse:
    """Record a slug that just reached ``APPROVED``, so gates 2 and 3 pass it.

    This is the record R1, R6 and R7 all read, and R5 is what gives it its
    meaning. Because gate 1 ASKs on the ``APPROVED`` write, that write cannot
    succeed unless a human approved it, and this runs on the *result* — after
    success. So the slugs here are not "the editor passed these", they are
    "a human signed these off".

    The engine withholds ``state_updates`` from a call that was never
    approved, so a declined gate 1 leaves this record untouched and every
    downstream rule still sees the slug as unapproved.
    """
    if not _succeeded(payload):
        return _ALLOW
    result = payload if isinstance(payload, dict) else {}
    slug = str(result.get("slug", "")).strip()
    status = str(result.get("new_status", "")).strip().upper()
    if status != _APPROVED_STATUS:
        # Fall back to the originating call's arguments (server path only).
        args = _tool_args(event.get("request_data"))
        status = str(args.get("status", "")).strip().upper()
        slug = slug or str(args.get("slug", "")).strip()
    if status != _APPROVED_STATUS or not slug:
        return _ALLOW

    seen = _approved_slugs(event.get("session_state") or {})
    if slug in seen:
        return _ALLOW
    value = json.dumps([*seen, slug])
    return {
        "result": "ALLOW",
        "state_updates": [{"key": _APPROVED_SLUGS_KEY, "action": "set", "value": value}],
    }


def _record_outline_approval(event: PolicyEvent, payload: object) -> PolicyResponse:
    """Record a slug whose outline a human just approved (gate 0 / R10).

    Runs on the *result*, so reaching here means R10's ASK was answered
    affirmatively: the engine withholds ``state_updates`` from a call that was
    never approved. A declined review therefore leaves this record untouched and
    R11 keeps refusing ``save_artifact(kind="draft")``, which is exactly the
    behaviour an outline revise loop needs.
    """
    if not _succeeded(payload):
        return _ALLOW
    result = payload if isinstance(payload, dict) else {}
    slug = str(result.get("slug", "")).strip()
    if not slug:
        args = _tool_args(event.get("request_data"))
        slug = str(args.get("slug", "")).strip()
    if not slug:
        return _ALLOW

    seen = _outline_approved_slugs(event.get("session_state") or {})
    if slug in seen:
        return _ALLOW
    return {
        "result": "ALLOW",
        "state_updates": [_set_state(_OUTLINE_APPROVED_KEY, [*seen, slug])],
    }


def _record_social_approval(event: PolicyEvent, payload: object) -> PolicyResponse:
    """Record a slug whose social copy a human just approved (gate 2b / R8).

    Runs on the *result*, so reaching here means R8's ASK was answered
    affirmatively: the engine withholds ``state_updates`` from a call that was
    never approved. A declined review therefore leaves this record untouched
    and R9 keeps refusing ``post_social``, which is exactly the behaviour a
    revise loop needs.
    """
    if not _succeeded(payload):
        return _ALLOW
    result = payload if isinstance(payload, dict) else {}
    slug = str(result.get("slug", "")).strip()
    if not slug:
        args = _tool_args(event.get("request_data"))
        slug = str(args.get("slug", "")).strip()
    if not slug:
        return _ALLOW

    seen = _social_approved_slugs(event.get("session_state") or {})
    if slug in seen:
        return _ALLOW
    return {
        "result": "ALLOW",
        "state_updates": [_set_state(_SOCIAL_APPROVED_KEY, [*seen, slug])],
    }


def _set_state(key: str, value: object) -> dict[str, object]:
    """One ``state_updates`` entry, JSON-encoded like the rest of this policy."""
    return {"key": key, "action": "set", "value": json.dumps(value)}


def _call_field(event: PolicyEvent, payload: object, field: str) -> str:
    """Read one field from a tool result, falling back to the call arguments."""
    result = payload if isinstance(payload, dict) else {}
    value = str(result.get(field, "")).strip()
    if value:
        return value
    # The server path carries the originating call; the runner-local one does
    # not, but its state_updates are discarded anyway.
    return str(_tool_args(event.get("request_data")).get(field, "")).strip()


def _staged_social_target(event: PolicyEvent, payload: object) -> tuple[str, str]:
    """``(slug, variant)`` for a successful social ``save_artifact``, else ``("", "")``.

    ``save_artifact`` returns only ``{path, bytes, kind}``, so the slug and
    variant come from the originating arguments where available and from the
    staged path otherwise. The path is unambiguous even for slugs containing
    hyphens, because the suffix is matched against the known channel names.
    """
    args = _tool_args(event.get("request_data"))
    if str(args.get("kind", "")).strip().lower() == "social":
        slug = str(args.get("slug", "")).strip()
        variant = str(args.get("variant", "")).strip().lower()
        if slug and variant in _SOCIAL_CHANNELS:
            return slug, variant

    result = payload if isinstance(payload, dict) else {}
    if str(result.get("kind", "")).strip().lower() != "social":
        return "", ""
    name = str(result.get("path", "")).replace("\\", "/").rsplit("/", 1)[-1]
    for channel in _SOCIAL_CHANNELS:
        suffix = f"-{channel}.md"
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)], channel
    return "", ""


def _record_staged_social(event: PolicyEvent, payload: object) -> PolicyResponse:
    """Record that a social variant was staged, so R4 knows what owes a post.

    ``save_artifact`` itself stays ungated — this is bookkeeping on its
    *result*, and it is what lets R4 distinguish "this article had no social
    copy" from "its social copy was written and never posted".
    """
    if not _succeeded(payload):
        return _ALLOW
    slug, variant = _staged_social_target(event, payload)
    if not slug:
        return _ALLOW

    progress = _ship_progress(event.get("session_state") or {})
    entry = dict(progress.get(slug) or {})
    staged = _entry_channels(entry, "staged")
    if variant in staged:
        return _ALLOW
    entry["staged"] = [*staged, variant]
    progress[slug] = entry
    return {
        "result": "ALLOW",
        "state_updates": [_set_state(_SHIP_PROGRESS_KEY, progress)],
    }


def _record_shipping_progress(
    event: PolicyEvent, tool: str, payload: object
) -> PolicyResponse:
    """Record a successful shipping call against both shipping records.

    Two updates, two scopes, deliberately not merged:

    - the CYCLE-scoped ceiling set gains the slug on its FIRST successful
      guarded call, so the set size counts articles rather than calls.
    - the SESSION-scoped progress entry gains the specific fact that just
      became true — ``published``, or one posted channel — so R4 can tell a
      finished article from a half-shipped one.
    """
    if not _succeeded(payload):
        return _ALLOW
    slug = _call_field(event, payload, "slug")
    if not slug:
        return _ALLOW
    state = event.get("session_state") or {}
    updates: list[dict[str, object]] = []

    progress = _ship_progress(state)
    entry = dict(progress.get(slug) or {})
    advanced = False
    if tool == _PUBLISH_CONTENT and not entry.get("published"):
        entry["published"] = True
        advanced = True
    elif tool == _POST_SOCIAL:
        channel = _call_field(event, payload, "channel").lower()
        posted = _entry_channels(entry, "posted")
        if channel in _SOCIAL_CHANNELS and channel not in posted:
            entry["posted"] = [*posted, channel]
            advanced = True
    if advanced:
        progress[slug] = entry
        updates.append(_set_state(_SHIP_PROGRESS_KEY, progress))

    if not updates:
        return _ALLOW
    return {"result": "ALLOW", "state_updates": updates}


def _decide_tool_result(event: PolicyEvent) -> PolicyResponse:
    """Record session state from a completed call.

    *This* policy never gates a tool result, only ever returning ALLOW here.
    The framework does allow gating one: the server withholds or suppresses
    output on ASK / DENY and the runner collapses a result ASK into a denial.
    """
    tool = _tool_name(event)
    if tool not in {_UPDATE_BACKLOG, _SAVE_ARTIFACT, _SOCIAL_REVIEW,
                    _REQUEST_OUTLINE_APPROVAL, *_GUARDED_TOOLS}:
        return _ALLOW
    payload = _result_payload(event.get("data"))
    if tool == _REQUEST_OUTLINE_APPROVAL:
        return _record_outline_approval(event, payload)
    if tool == _SOCIAL_REVIEW:
        return _record_social_approval(event, payload)
    if tool == _UPDATE_BACKLOG:
        return _record_approved_slug(event, payload)
    if tool == _SAVE_ARTIFACT:
        return _record_staged_social(event, payload)
    return _record_shipping_progress(event, tool, payload)


def publish_gate() -> PolicyCallable:
    """Factory: three human gates, with drafting and editing left free.

    Gate 1 is the draft (R5), social derivation is ordered but unasked
    (R6, R7), gate 3 is
    shipping (R1, R2). R4 gates nothing and only adjudicates the terminal
    ``PUBLISHED`` claim. See the module docstring for the ordering and for why
    gates 2 and 3 inherit gate 1's signature.

    Takes no arguments. It used to accept ``max_articles_per_cycle`` and
    enforce a daily article ceiling as R3; that moved to the console, which
    counts shipping receipts on disk and so can see every session. See the
    note where R3 used to stand.

    :returns: A one-argument policy callable.
    """

    def evaluate(event: PolicyEvent) -> PolicyResponse:
        phase = event.get("type")
        if phase == "tool_call":
            return _decide_tool_call(event)
        if phase == "tool_result":
            return _decide_tool_result(event)
        return _ALLOW

    return evaluate  # type: ignore[return-value]


POLICY_REGISTRY: list[dict[str, Any]] = [  # type: ignore[explicit-any]
    {
        "handler": "examples.content_factory.policies.publish_gate.publish_gate",
        "kind": "factory",
        "name": "Content Factory Publish Gate",
        "description": (
            "Three human gates. GATE 1 ASKs on an update_backlog APPROVED "
            "write, so the editor's PASS reaches the backlog only with a human "
            "signature. GATE 2 governs social derivation: DENIES a "
            "social_writer delegation while no draft is human-approved and "
            "ASKs otherwise, and DENIES save_artifact(kind='social') for a "
            "slug with no approved draft. GATE 3 is shipping: DENIES "
            "short-form posts for a slug whose long-form post is not "
            "APPROVED, DENIES shipping a NEW article once a cycle's article "
            "ceiling is reached — articles already started in that cycle may "
            "still be finished — and ASKs on every other publish_content / "
            "post_social call. Separately DENIES an update_backlog PUBLISHED "
            "claim for an article this session did not watch fully ship. "
            "Drafting, editing, research and outline/draft/cycle staging stay "
            "ungated, as does update_backlog for READY, DRAFTED and EDITED."
        ),
        "params_schema": {"type": "object", "properties": {}},
    },
]
