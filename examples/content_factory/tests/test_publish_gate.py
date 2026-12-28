"""Executable spec for ``policies/publish_gate.py``.

Seven interacting rules — three human gates, plus R4's completion check —
over two differently-scoped pieces of session state is more than a reader can
verify by eye, so the behaviour is pinned here.

Run it either way::

    python examples/content_factory/tests/test_publish_gate.py
    pytest examples/content_factory/tests/

Stdlib only. The policy imports ``omnigent.policies.schema`` for its type
aliases; if Omnigent is not installed, a stub stands in for those names (they
are annotations only, never evaluated at runtime) so the suite still runs on a
bare checkout.

This directory is NOT ``tools/python/``, so nothing here is auto-discovered as
an agent tool -- keep it that way.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path

EXAMPLE_ROOT = Path(__file__).resolve().parent.parent
POLICY_PATH = EXAMPLE_ROOT / "policies" / "publish_gate.py"


def _load_policy_module() -> types.ModuleType:
    """Import the policy by path, stubbing its type-only dependency if needed."""
    try:  # pragma: no cover - depends on the environment, not the policy
        import omnigent.policies.schema  # noqa: F401
    except ImportError:
        schema = types.ModuleType("omnigent.policies.schema")
        for name in ("PolicyCallable", "PolicyEvent", "PolicyResponse"):
            setattr(schema, name, dict)
        policies = types.ModuleType("omnigent.policies")
        policies.schema = schema  # type: ignore[attr-defined]
        omnigent = types.ModuleType("omnigent")
        omnigent.policies = policies  # type: ignore[attr-defined]
        sys.modules.setdefault("omnigent", omnigent)
        sys.modules.setdefault("omnigent.policies", policies)
        sys.modules.setdefault("omnigent.policies.schema", schema)

    spec = importlib.util.spec_from_file_location("publish_gate_under_test", POLICY_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pg = _load_policy_module()

MAX_ARTICLES = 3
SERVER = {"conversation_id": "conv-under-test"}  # state is authoritative
RUNNER_LOCAL = {"conversation_id": None}  # no engine, no persisted state


# ── a miniature policy engine ───────────────────────────────────────────────


def gate():
    """A fresh policy callable.

    Takes no arguments: the daily article ceiling moved out of this policy to
    the console, because its record was per-session and so never fired once a
    cycle ran one session per slug.
    """
    return pg.publish_gate()


class Session:
    """One conversation's ``session_state`` plus the engine's SET semantics.

    Mirrors ``PolicyEngine.apply_state_updates``: SET overwrites, and updates
    returned alongside an ASK are withheld (the engine does not persist state
    for a call that has not been approved yet).
    """

    def __init__(self, context: dict[str, object] | None = None) -> None:
        self.state: dict[str, object] = {}
        self.context = SERVER if context is None else context
        self.evaluate = gate()

    # -- phases ----------------------------------------------------------

    def call(self, tool: str, **arguments: object) -> dict[str, object]:
        """A ``tool_call`` event: the gating decision, no state applied."""
        return self.evaluate(
            {
                "type": "tool_call",
                "target": tool,
                "data": {"name": tool, "arguments": arguments},
                "context": self.context,
                "session_state": self.state,
            }
        )

    def result(self, tool: str, payload: dict[str, object], **arguments: object):
        """A ``tool_result`` event, with any ``state_updates`` applied."""
        response = self.evaluate(
            {
                "type": "tool_result",
                "target": tool,
                # Tool output reaches the policy JSON-encoded on the server path.
                "data": {"result": json.dumps(payload)},
                "request_data": {"name": tool, "arguments": arguments},
                "context": self.context,
                "session_state": self.state,
            }
        )
        self._apply(response)
        return response

    def _apply(self, response: dict[str, object]) -> None:
        if response.get("result") == "ASK":
            return
        for update in response.get("state_updates") or []:
            assert update["action"] == "set", update
            self.state[update["key"]] = update["value"]

    # -- convenience flows ------------------------------------------------

    def gate0(self, slug: str) -> dict[str, object]:
        """Step 2a's gating decision: R10's ASK on the staged outline."""
        return self.call("request_outline_approval", slug=slug)

    def approve_outline(self, slug: str) -> None:
        """Gate 0 having been approved: the angle is signed off.

        Required before any draft can be staged now. R11 denies drafting for a
        slug whose outline no human read, which is what makes the cheap gate
        impossible to skip on the way to the expensive step.
        """
        self.result(
            "request_outline_approval",
            {"slug": slug, "outline": "## working title\n- a point"},
            slug=slug,
        )

    def gate1(self, slug: str) -> dict[str, object]:
        """Step 8's gating decision: gate 1's ASK on the APPROVED write."""
        return self.call("update_backlog", slug=slug, status="APPROVED")

    def derive_social(self, slug: str = "", **overrides: object) -> dict[str, object]:
        """Step 9's gating decision: gate 2's rule on the social delegation."""
        arguments: dict[str, object] = {
            "agent": "social_writer",
            "title": f"social copy {slug}".strip(),
            "args": {"brief": f"derive an X thread and a LinkedIn post for {slug}"},
        }
        arguments.update(overrides)
        return self.call("sys_session_send", **arguments)

    def stage_social_call(self, slug: str, variant: str = "x") -> dict[str, object]:
        """Step 10's gating decision: gate 2's slug-exact backstop."""
        return self.call("save_artifact", kind="social", slug=slug, variant=variant)

    def gate2b(self, slug: str) -> dict[str, object]:
        """Step 10a's gating decision: R8's ASK on the staged social copy."""
        return self.call("request_social_approval", slug=slug)

    def approve_social(self, slug: str) -> None:
        """Gate 2b having been approved: the copy is signed off.

        Required before ``post_social`` now. R9 denies posting copy no human
        read, which is the hole that let four social files reach disk with no
        approval recorded against any of them.
        """
        self.result(
            "request_social_approval",
            {"slug": slug, "variants": {"x": "...", "linkedin": "..."}},
            slug=slug,
        )

    def approve(self, slug: str) -> None:
        """Step 8 having been approved at gate 1: the entry reaches APPROVED."""
        self.result(
            "update_backlog",
            {"slug": slug, "old_status": "DRAFTED", "new_status": "APPROVED"},
            slug=slug,
            status="APPROVED",
        )

    def stage_social(self, slug: str, *variants: str) -> None:
        """Step 10: stage the short-form copy, and observe what was staged."""
        for variant in variants:
            self.result(
                "save_artifact",
                {
                    "path": f"/repo/examples/content_factory/artifacts/social/{slug}-{variant}.md",
                    "bytes": 128,
                    "kind": "social",
                },
                kind="social",
                slug=slug,
                variant=variant,
            )

    def publish(self, slug: str) -> None:
        self.result("publish_content", {"slug": slug, "published": ["p"]}, slug=slug)

    def post(self, slug: str, channel: str) -> None:
        self.result(
            "post_social",
            {"slug": slug, "channel": channel, "simulated": True, "record": "r"},
            slug=slug,
            channel=channel,
        )

    def ship(self, slug: str, *channels: str) -> None:
        """A full article: approve, stage, approve the copy, publish, post."""
        self.approve(slug)
        self.stage_social(slug, *channels)
        if channels:
            self.approve_social(slug)
        self.publish(slug)
        for channel in channels:
            self.post(slug, channel)

    def mark_published(self, slug: str) -> dict[str, object]:
        """Step 13: the claim R4 adjudicates."""
        return self.call("update_backlog", slug=slug, status="PUBLISHED")

    # -- views over state -------------------------------------------------

    def approved(self) -> list[str]:
        return pg._approved_slugs(self.state)

    def social_approved(self) -> list[str]:
        return pg._social_approved_slugs(self.state)

    def progress(self, slug: str) -> dict[str, object]:
        return pg._ship_progress(self.state).get(slug, {})


class clock_at:
    """Freeze the policy's clock, to exercise the UTC-day cycle boundary."""

    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __enter__(self):
        self.real = pg.datetime
        moment = self.moment

        class Frozen:
            @staticmethod
            def now(tz=None):
                return moment

        pg.datetime = Frozen
        return self

    def __exit__(self, *_exc) -> None:
        pg.datetime = self.real


# ══ the article ceiling: gone from here, enforced by the console ═══════════
#
# R3 used to live here and these four tests covered it: the ceiling counted
# ARTICLES rather than guarded calls, let you finish an article you had already
# started, reset on the UTC day boundary, and was not consumed by a failed call.
#
# It was removed rather than relaxed. Every record this policy keeps lives in
# per-session ``session_state``, so a cycle that runs one session per slug has
# each session counting only its own article -- measured at a ceiling of 3, the
# fourth article is DENIED sequentially and ALLOWED across four sessions. A
# limit that silently stops applying is worse than no limit.
#
# It now lives in the console, which counts shipping receipts on DISK via
# ``content_store.shipped_today`` and therefore sees every session. Its spec is
# ``tests/test_console_registry.py`` (admission) and
# ``tests/test_console_scheduler.py`` (the ceiling blocking a dispatch).


# ══ R1 / R2 — unchanged by R4 ══════════════════════════════════════════════


def test_r1_denies_social_before_the_blog_is_approved():
    s = Session()
    denied = s.call("post_social", slug="never-approved", channel="linkedin")
    assert denied["result"] == "DENY"
    assert "is not approved" in denied["reason"]


def test_r1_does_not_apply_to_publish_content():
    assert Session().call("publish_content", slug="never-approved")["result"] == "ASK"


def test_r2_asks_and_names_the_artifact():
    s = Session()
    s.approve("echo")
    s.approve_social("echo")
    social = s.call("post_social", slug="echo", channel="x")
    assert social["result"] == "ASK"
    assert "x short-form post" in social["reason"]
    blog = s.call("publish_content", slug="echo")
    assert blog["result"] == "ASK"
    assert "long-form blog draft" in blog["reason"]


def test_r1_still_precedes_r3():
    s = Session()
    for slug in ("a1", "a2", "a3"):
        s.ship(slug, "x")
    denied = s.call("post_social", slug="unapproved-at-ceiling", channel="x")
    # The sequencing violation is the more useful message.
    assert "is not approved" in denied["reason"]


def test_runner_local_path_defers_both_stateful_shipping_rules():
    local = Session(RUNNER_LOCAL)
    assert local.call("post_social", slug="never-approved", channel="x")["result"] == "ASK"
    at_ceiling = Session()
    for slug in ("a1", "a2", "a3"):
        at_ceiling.ship(slug, "x")
    local.state = at_ceiling.state
    assert local.call("publish_content", slug="brand-new")["result"] == "ASK"


# ══ the ungated tier ═══════════════════════════════════════════════════════


def test_the_producing_tier_is_never_gated():
    at_ceiling = Session()
    for slug in ("a1", "a2", "a3"):
        at_ceiling.ship(slug, "x")
    for context in (SERVER, RUNNER_LOCAL):
        for state in ({}, at_ceiling.state):
            s = Session(context)
            s.state = dict(state)
            for tool in ("read_backlog", "read_artifact"):
                assert s.call(tool, slug="whatever", status="PUBLISHED") == {"result": "ALLOW"}


def test_update_backlog_is_free_for_every_work_in_progress_status():
    s = Session()
    for status in ("READY", "DRAFTED", "EDITED"):
        assert s.call("update_backlog", slug="never-shipped", status=status) == {
            "result": "ALLOW"
        }, status
    # The two interesting statuses, for opposite reasons: APPROVED is a
    # decision (gate 1), PUBLISHED is a claim (R4).
    assert s.gate1("never-shipped")["result"] == "ASK"
    assert s.mark_published("never-shipped")["result"] == "DENY"


def test_work_in_progress_statuses_are_free_on_the_runner_local_path():
    local = Session(RUNNER_LOCAL)
    for status in ("READY", "DRAFTED", "EDITED"):
        assert local.call("update_backlog", slug="runner-local", status=status) == {
            "result": "ALLOW"
        }, status


# ══ R4 — PUBLISHED must match what shipped ═════════════════════════════════


def test_r4_denies_published_for_an_article_that_never_shipped():
    s = Session()
    s.approve("golf")
    denied = s.mark_published("golf")
    assert denied["result"] == "DENY"
    assert "no successful publish_content or post_social" in denied["reason"]


def test_r4_denies_published_when_only_the_blog_published():
    """The realistic failure: staged social copy that never went out."""
    s = Session()
    s.approve("hotel")
    s.stage_social("hotel", "x", "linkedin")
    s.publish("hotel")
    denied = s.mark_published("hotel")
    assert denied["result"] == "DENY"
    assert "half shipped" in denied["reason"]
    assert "x, linkedin" in denied["reason"]


def test_r4_denies_published_when_one_staged_channel_is_outstanding():
    s = Session()
    s.approve("india")
    s.stage_social("india", "x", "linkedin")
    s.publish("india")
    s.post("india", "x")
    denied = s.mark_published("india")
    assert denied["result"] == "DENY"
    assert "linkedin" in denied["reason"]
    assert "x," not in denied["reason"]  # the posted channel is not listed


def test_r4_denies_published_when_the_blog_never_published():
    s = Session()
    s.approve("juliet")
    s.stage_social("juliet", "x")
    s.post("juliet", "x")
    denied = s.mark_published("juliet")
    assert denied["result"] == "DENY"
    assert "publish_content has not succeeded" in denied["reason"]


def test_r4_allows_published_after_a_complete_ship_in_this_session():
    """The normal step-12 -> step-13 flow."""
    s = Session()
    s.ship("kilo", "x", "linkedin")
    assert s.progress("kilo") == {
        "staged": ["x", "linkedin"],
        "published": True,
        "posted": ["x", "linkedin"],
    }
    assert s.mark_published("kilo") == {"result": "ALLOW"}


def test_r4_measures_completeness_against_what_was_staged():
    """A cycle may legitimately produce only one social variant."""
    s = Session()
    s.ship("lima", "linkedin")
    assert s.mark_published("lima") == {"result": "ALLOW"}


def test_r4_treats_an_article_with_no_staged_social_as_complete_once_published():
    """A documented limit: R4 cannot demand a post nobody wrote."""
    s = Session()
    s.approve("mike")
    s.publish("mike")
    assert s.mark_published("mike") == {"result": "ALLOW"}


def test_r4_reads_the_staged_path_when_arguments_are_absent():
    """Slugs containing hyphens still resolve, because the suffix is matched."""
    s = Session()
    s.approve("multi-word-slug")
    s.result(
        "save_artifact",
        {"path": "artifacts/social/multi-word-slug-linkedin.md", "bytes": 10, "kind": "social"},
    )
    assert s.progress("multi-word-slug") == {"staged": ["linkedin"]}
    s.publish("multi-word-slug")
    assert s.mark_published("multi-word-slug")["result"] == "DENY"
    s.post("multi-word-slug", "linkedin")
    assert s.mark_published("multi-word-slug") == {"result": "ALLOW"}


def test_r4_defers_on_the_runner_local_path():
    """No persisted state there, so denying would fail EVERY local write."""
    local = Session(RUNNER_LOCAL)
    assert local.mark_published("never-shipped") == {"result": "ALLOW"}


def test_r4_survives_the_midnight_straddle():
    """A publish at 23:59 and its status write at 00:01 must still be ALLOWED.

    This is why R4 reads the session-scoped progress record: an article does
    not become unshipped at midnight. A day-scoped record would have, which is
    what the now-removed ceiling used -- and why the two were never allowed to
    share a key.
    """
    s = Session()
    s.ship("november", "x", "linkedin")
    assert s.mark_published("november") == {"result": "ALLOW"}

    with clock_at(datetime.now(UTC) + timedelta(days=1)):
        assert s.progress("november")["published"] is True  # survives midnight
        assert s.mark_published("november") == {"result": "ALLOW"}


def test_ship_progress_is_session_scoped_and_never_resets():
    """What is left after the day-scoped ceiling record was removed.

    This file used to assert that two scopes coexisted without leaking into
    each other. Only one remains, and its defining property is the one the
    ceiling did NOT have: it accumulates for the life of the session and does
    not roll over at midnight.
    """
    s = Session()
    s.ship("oscar", "x")
    with clock_at(datetime.now(UTC) + timedelta(days=2)):
        s.ship("papa", "x")
    progress = pg._ship_progress(s.state)
    assert sorted(progress) == ["oscar", "papa"], "both days, one record"


# ══ R4 must not disturb the other rules ═══════════════════════════════════


def test_an_approved_write_still_registers_with_r4_present():
    s = Session()
    assert s.gate1("quebec")["result"] == "ASK"
    s.approve("quebec")
    assert s.approved() == ["quebec"]
    s.approve_social("quebec")
    assert s.call("post_social", slug="quebec", channel="x")["result"] == "ASK"


def test_a_published_write_neither_removes_nor_forges_an_approval():
    s = Session()
    s.ship("romeo", "x")
    assert s.approved() == ["romeo"]
    recorded = s.result(
        "update_backlog",
        {"slug": "romeo", "old_status": "APPROVED", "new_status": "PUBLISHED"},
        slug="romeo",
        status="PUBLISHED",
    )
    assert recorded == {"result": "ALLOW"}  # no state_updates
    assert s.approved() == ["romeo"]  # R1's record survives
    assert s.call("post_social", slug="romeo", channel="linkedin")["result"] == "ASK"

    # ...and PUBLISHED alone never forges an approval.
    fresh = Session()
    fresh.result(
        "update_backlog",
        {"slug": "sierra", "old_status": "READY", "new_status": "PUBLISHED"},
        slug="sierra",
        status="PUBLISHED",
    )
    assert fresh.approved() == []
    assert fresh.call("post_social", slug="sierra", channel="x")["result"] == "DENY"


# ══ GATE 1 — R5, the draft needs a human signature ════════════════════════


def test_gate1_asks_on_the_approved_write():
    s = Session()
    decision = s.gate1("tango")
    assert decision["result"] == "ASK"
    # The reason has to tell the human WHERE to edit, because gate 2 derives
    # social copy from that file as it stands.
    assert "artifacts/drafts/tango.md" in decision["reason"]
    assert "tango" in decision["reason"]


def test_gate1_is_stateless_so_it_survives_the_runner_local_path():
    # R5 is the only gate with no coarse builtin behind it: guarded_tools
    # names publish_content and post_social only. A stateful R5 would defer
    # locally and leave gate 1 missing entirely.
    local = Session(RUNNER_LOCAL)
    assert local.gate1("uniform")["result"] == "ASK"


def test_gate1_asks_again_for_a_slug_already_approved():
    # Deliberate: re-signing something already signed is harmless, and the
    # alternative failure — a second cycle inheriting the first signature —
    # is not.
    s = Session()
    s.approve("victor")
    assert s.gate1("victor")["result"] == "ASK"


def test_a_declined_gate1_records_nothing_and_blocks_both_later_gates():
    # The engine withholds state_updates from a call that was not approved,
    # which Session._apply mirrors. So a declined gate 1 never reaches a
    # tool_result and the approval record stays empty.
    s = Session()
    assert s.gate1("whiskey")["result"] == "ASK"
    assert s.approved() == []
    assert s.derive_social("whiskey")["result"] == "DENY"
    assert s.stage_social_call("whiskey")["result"] == "DENY"
    assert s.call("post_social", slug="whiskey", channel="x")["result"] == "DENY"


# ══ R6 — social copy is ORDERED after gate 1, but not separately approved ══
#
# R6 used to ASK as well as DENY. The card was removed: gate 1 had just signed
# the draft and no social copy existed yet, so it collected a second signature
# on one decision before there was anything new to read. What survives is the
# ordering guarantee -- copy cannot be derived from an unsigned draft -- and
# the human reads the copy itself at gate 2b.


def test_r6_denies_derivation_before_any_draft_is_approved():
    s = Session()
    decision = s.derive_social("xray")
    assert decision["result"] == "DENY"
    assert "human-approved" in decision["reason"]


def test_r6_allows_derivation_once_a_draft_is_human_approved():
    """The behaviour change: approved means proceed, with no second card."""
    s = Session()
    s.approve("yankee")
    assert s.derive_social("yankee") == {"result": "ALLOW"}


def test_r6_does_not_ask_when_the_payload_names_no_known_slug():
    """The payload is prose with no slug, which used only to name the ASK.

    With no ASK to name, an approved session simply proceeds; the slug-exact
    decision was always R7's.
    """
    s = Session()
    s.approve("zulu")
    decision = s.derive_social(title="social copy", args={"brief": "do the thing"})
    assert decision == {"result": "ALLOW"}


def test_r6_leaves_the_drafting_and_editing_delegations_free():
    s = Session()
    for agent in ("blog_writer", "editor"):
        assert s.derive_social("alpha", agent=agent) == {"result": "ALLOW"}


def test_r6_abstains_entirely_on_the_runner_local_path():
    """The cost of removing the ASK, pinned deliberately.

    The DENY is stateful and defers with no state, and the ASK that used to
    remain is gone -- so locally R6 stops guarding social derivation at all.
    Gate 2b and gate 3 are what still stand in front of shipping there.
    """
    local = Session(RUNNER_LOCAL)
    assert local.derive_social("bravo") == {"result": "ALLOW"}


def test_a_session_id_send_is_not_seen_by_r6():
    # Documented hole: continuing an already-open social_writer session
    # carries no agent name. R7 is what catches the output of such a turn.
    s = Session()
    assert s.derive_social(agent=None, session_id="sess-1") == {"result": "ALLOW"}


# ══ GATE 2 — R7, the slug-exact backstop on staging ═══════════════════════


def test_r7_denies_staging_social_copy_for_an_unapproved_slug():
    s = Session()
    s.approve("charlie")
    decision = s.stage_social_call("delta")  # a DIFFERENT slug
    assert decision["result"] == "DENY"
    assert "delta" in decision["reason"]


def test_r7_allows_staging_without_a_second_prompt():
    # Gate 2 is one gate, not two: the human answered R6 already, so staging
    # each variant must not ask again.
    s = Session()
    s.approve("echo")
    for variant in ("x", "linkedin"):
        assert s.stage_social_call("echo", variant) == {"result": "ALLOW"}


def test_r7_leaves_every_other_artifact_kind_free():
    """Only ``social`` (R7) and ``draft`` (R11) are gated.

    ``draft`` left this list when gate 0 arrived: drafting is the expensive
    step, so R11 refuses to stage one for a slug whose outline no human
    approved. ``outline`` itself stays free -- the gate is the explicit
    ``request_outline_approval`` call, not the staging that precedes it, which
    is the same split gate 2b uses for social copy.
    """
    s = Session()  # nothing approved at all
    for kind in ("outline", "cycle", "dashboard"):
        assert s.call("save_artifact", kind=kind, slug="foxtrot") == {"result": "ALLOW"}


def test_r11_denies_a_draft_for_a_slug_with_no_approved_outline():
    """Gate 0's backstop: the policy, not the prompt, is what stops drafting."""
    s = Session()
    verdict = s.call("save_artifact", kind="draft", slug="foxtrot")
    assert verdict["result"] == "DENY"
    assert "request_outline_approval" in verdict["reason"]


def test_r11_allows_a_draft_once_the_outline_is_approved():
    """And is slug-exact, so one approval does not unlock a different entry."""
    s = Session()
    s.approve_outline("foxtrot")
    assert s.call("save_artifact", kind="draft", slug="foxtrot") == {"result": "ALLOW"}
    assert s.call("save_artifact", kind="draft", slug="golf")["result"] == "DENY"


def test_r11_defers_on_the_runner_local_path():
    """Same deferral as R7: never judge on state known to be missing."""
    local = Session(RUNNER_LOCAL)
    assert local.call("save_artifact", kind="draft", slug="golf") == {"result": "ALLOW"}


def test_r10_asks_on_the_outline_review_and_names_its_tool():
    """The console recovers tool identity from the reason; see R8's note."""
    s = Session()
    verdict = s.call("request_outline_approval", slug="foxtrot")
    assert verdict["result"] == "ASK"
    assert "request_outline_approval:" in verdict["reason"]


def test_r7_defers_on_the_runner_local_path():
    local = Session(RUNNER_LOCAL)
    assert local.stage_social_call("golf") == {"result": "ALLOW"}


# ══ the three gates in workflow order ══════════════════════════════════════


def test_the_four_gates_fire_in_order_and_each_unlocks_the_next():
    s = Session()
    slug = "hotel"

    # Step 2: blog_writer's outline is staged. Staging is free; the gate is the
    # explicit review call that follows it.
    assert s.call("save_artifact", kind="outline", slug=slug) == {"result": "ALLOW"}

    # Before gate 0, drafting is shut -- the expensive step cannot start until
    # a human has signed off the angle.
    assert s.call("save_artifact", kind="draft", slug=slug)["result"] == "DENY"

    # GATE 0.
    assert s.gate0(slug)["result"] == "ASK"
    s.approve_outline(slug)

    # Steps 3-7 are now unattended: draft, DRAFTED, editor verdict. A revision
    # round re-stages the draft repeatedly and each of those passes.
    assert s.call("save_artifact", kind="draft", slug=slug) == {"result": "ALLOW"}
    assert s.call("save_artifact", kind="draft", slug=slug) == {"result": "ALLOW"}
    assert s.call("update_backlog", slug=slug, status="OUTLINED") == {"result": "ALLOW"}
    assert s.call("update_backlog", slug=slug, status="DRAFTED") == {"result": "ALLOW"}
    assert s.derive_social(slug, agent="editor") == {"result": "ALLOW"}

    # Before gate 1, every later gate is shut.
    assert s.derive_social(slug)["result"] == "DENY"
    assert s.stage_social_call(slug)["result"] == "DENY"
    assert s.gate2b(slug)["result"] == "DENY"
    assert s.call("post_social", slug=slug, channel="x")["result"] == "DENY"

    # GATE 1.
    assert s.gate1(slug)["result"] == "ASK"
    s.approve(slug)

    # Derivation and staging now both follow silently on gate 1's signature:
    # R6 stops refusing and does not ask, so no card sits between approving the
    # draft and having copy to read at gate 2b.
    assert s.derive_social(slug) == {"result": "ALLOW"}
    assert s.stage_social_call(slug) == {"result": "ALLOW"}
    s.stage_social(slug, "x", "linkedin")

    # GATE 2b. Staging is silent, so this is the only point a human reads the
    # copy. Until it is answered, posting stays shut even though the ARTICLE
    # is approved -- an approved draft never implied approved short-form copy.
    assert s.call("post_social", slug=slug, channel="x")["result"] == "DENY"
    assert s.gate2b(slug)["result"] == "ASK"
    s.approve_social(slug)
    assert s.social_approved() == [slug]

    assert s.call("save_artifact", kind="cycle", slug=slug) == {"result": "ALLOW"}

    # GATE 3.
    assert s.call("publish_content", slug=slug)["result"] == "ASK"
    assert s.call("post_social", slug=slug, channel="x")["result"] == "ASK"

    # R4 still refuses the terminal claim until everything has shipped.
    assert s.mark_published(slug)["result"] == "DENY"
    s.publish(slug)
    s.post(slug, "x")
    assert s.mark_published(slug)["result"] == "DENY"  # linkedin outstanding
    s.post(slug, "linkedin")
    assert s.mark_published(slug) == {"result": "ALLOW"}


# ══ the tool's vocabulary and the gate's routing must agree ═══════════


def _tool_valid_statuses() -> tuple[str, ...]:
    """Read ``VALID_STATUSES`` out of the tool source without importing it.

    ``tools/python/update_backlog.py`` imports ``omnigent_client.tools`` at
    module level, which a bare checkout does not have. The literal is parsed
    instead, so this invariant holds with or without Omnigent installed.
    """
    import ast

    tool_source = (EXAMPLE_ROOT / "tools" / "python" / "update_backlog.py").read_text(
        encoding="utf-8"
    )
    for node in ast.parse(tool_source).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "VALID_STATUSES" for t in node.targets
        ):
            return tuple(ast.literal_eval(node.value))
    raise AssertionError("VALID_STATUSES not found in update_backlog.py")


def test_every_status_the_tool_accepts_has_a_deliberate_verdict():
    """A new backlog status must not quietly arrive ungated.

    The tool decides what statuses exist; the gate decides which ones mean
    something. Adding one to ``VALID_STATUSES`` without deciding its verdict
    here is exactly how a gate gets bypassed by accident, so the two files are
    pinned to each other.
    """
    expected = {
        "READY": "ALLOW",  # the first state an entry can be in
        # ALLOW deliberately. The human signature for the outline is recorded
        # by R10 on request_outline_approval, and R11 enforces it on the draft
        # artifact. Gating this write too would ask the same question twice.
        "OUTLINED": "ALLOW",
        "DRAFTED": "ALLOW",
        "EDITED": "ALLOW",
        "APPROVED": "ASK",  # gate 1
        "PUBLISHED": "DENY",  # R4, for a session that watched nothing ship
    }
    statuses = _tool_valid_statuses()
    assert set(statuses) == set(expected), (
        f"update_backlog accepts {sorted(statuses)} but this test knows about "
        f"{sorted(expected)}. Decide the new status's verdict rather than "
        f"deleting this assertion."
    )
    for status, verdict in expected.items():
        s = Session()
        decision = s.call("update_backlog", slug="whatever", status=status)
        assert decision["result"] == verdict, (status, decision)


def test_the_status_vocabulary_stays_closed():
    """``READY`` is the first state; there is no pre-READY parking status.

    ``DRAFT`` specifically must stay out: it is one character from ``DRAFTED``
    and would mean the opposite thing, so accepting it would turn a typo in
    the supervisor's step-5 write into a successful write. An entry you do not
    want drafted yet simply is not ``READY``.
    """
    statuses = _tool_valid_statuses()
    assert statuses[0] == "READY", statuses
    assert "DRAFT" not in statuses, statuses


# ══ the config still binds after the rename ═══════════════════════════════


def test_config_yaml_binds_the_renamed_argument():
    try:
        import yaml
    except ImportError:  # pragma: no cover - bare checkout
        print("    (skipped: PyYAML not installed)")
        return
    import inspect

    config = yaml.safe_load((EXAMPLE_ROOT / "config.yaml").read_text(encoding="utf-8"))
    policy = config["guardrails"]["policies"]["publish_gate"]["function"]
    assert policy["path"].endswith("publish_gate.publish_gate")
    # No arguments at all now. A leftover `arguments:` block would be bound to
    # the factory signature at agent load time and fail with a TypeError, so an
    # empty mapping here is load-bearing, not cosmetic.
    arguments = policy.get("arguments") or {}
    assert arguments == {}, f"publish_gate takes no arguments, found {arguments!r}"
    inspect.signature(pg.publish_gate).bind(**arguments)
    assert pg.publish_gate(**arguments) is not None


# ── plain-python runner ────────────────────────────────────────────────────


def main() -> int:
    tests = [(n, o) for n, o in sorted(globals().items()) if n.startswith("test_") and callable(o)]
    failures: list[str] = []
    print(f"publish_gate: {len(tests)} cases\n")
    for name, test in tests:
        try:
            test()
        except Exception as error:  # noqa: BLE001 - a test runner reports everything
            failures.append(f"{name}: {type(error).__name__}: {error}")
            print(f"  FAIL  {name}")
        else:
            print(f"  ok    {name}")
    print()
    if failures:
        print(f"{len(failures)} FAILED:")
        for failure in failures:
            print("  -", failure)
        return 1
    print(f"all {len(tests)} publish_gate cases passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
